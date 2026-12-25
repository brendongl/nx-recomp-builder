#!/usr/bin/env python3
"""The build: your disc in, a folder for the Switch's SD card out.

    python pipeline.py --disc "Game (USA).iso"          build in this terminal
    python pipeline.py --disc X --jobs 4                fewer compiler jobs (less memory)
    python pipeline.py --events ...                     also print @@{json} progress lines (the window uses these)

Everything about the game is in game.toml next to this file; nothing here is specific to one
port. The steps:

    disc       find the disc, open a .7z if that is what it is, check it is the supported edition
    unpack     put the game on the SD card folder: the disc image as it is (on_card = "iso") or its files
    toolchain  download devkitPro's Switch compiler (first run only), from devkitPro's own server
    recompile  translate the game's code to C++ with the port's recompiler
    compile    compile the port for the Switch
    finish     put the program next to the game files, write a list of what is there

Each step remembers what it did, so a stopped build carries on where it was.
"""
import argparse
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import time
import tomllib

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import devkitpro  # noqa: E402
import xiso  # noqa: E402

GAME = tomllib.loads((HERE / "game.toml").read_text(encoding="utf-8"))
SOURCE = HERE.parent
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""

# In a bundle the source is app/source and the tools are in app/tools; in a development tree the
# tools come from PATH and the port's own build folder, and the work goes in builder-work/.
BUNDLE = (SOURCE.parent / "bundle.json").is_file()
if BUNDLE:
    APP = SOURCE.parent
    ROOT = APP.parent
    TOOLS = APP / "tools"
    WORK = APP / "work"
    OUTPUT = ROOT / "output"
else:
    APP = ROOT = SOURCE
    TOOLS = None
    WORK = SOURCE / "builder-work"
    OUTPUT = WORK / "output"

SD_FOLDER = GAME["game"]["sd_folder"].strip("/")
SD = OUTPUT / "SD card"
TARGET = SD.joinpath(*SD_FOLDER.split("/"))
NEED_FREE_GB = float(GAME.get("build", {}).get("need_free_gb", 8))
# devkitPro builds its Linux compiler on Debian 12: it needs glibc 2.36 or newer
MIN_GLIBC = (2, 36)
STEPS = [("disc", "Check your disc"), ("unpack", "Copy the game files"), ("toolchain", "Get the Switch compiler"),
         ("recompile", "Translate the game code"), ("compile", "Compile for Switch"), ("finish", "Make the SD card folder")]
EVENTS = False
LOG = None
# "iso": the disc image goes onto the card as it is (ports that read .iso files, the usual way); "cci": compressed to a
# CCI image by the port's xiso_cci host tool (about 40% of the size); "files": unpacked
ON_CARD = GAME["disc"].get("on_card", "files")
CARD_EXT = {"iso": ".iso", "cci": ".cci"}.get(ON_CARD)
DISC_STAMP = ""  # path|size|mtime of a .7z disc, so a later run knows its files are already unpacked


class Stop(Exception):
    def __init__(self, message, hint=""):
        super().__init__(message)
        self.message, self.hint = message, hint


def event(**kw):
    if EVENTS:
        print("@@" + json.dumps(kw), flush=True)


def say(text):
    print(text, flush=True)
    if LOG:
        LOG.write(text + "\n")
        LOG.flush()


def progress(step, value, note=None):
    kw = {"t": "progress", "id": step, "value": round(max(0.0, min(1.0, value)), 4)}
    if note is not None:
        kw["note"] = note
    event(**kw)


# ---- tools ----

def tool(name):
    """A bundled tool, or the system's in a development tree."""
    if TOOLS:
        for p in (TOOLS / name / "bin" / (name + EXE), TOOLS / name / (name + EXE), TOOLS / "bin" / (name + EXE)):
            if p.is_file():
                return str(p)
    found = shutil.which(name)
    if found:
        return found
    raise Stop(f"{name} is missing.", "The bundle looks incomplete: download it again.")


def host_tool(name):
    if TOOLS:
        p = TOOLS / "host" / (name + EXE)
        if p.is_file():
            return str(p)
    for p in (SOURCE / "build" / "tools" / (name + EXE), WORK / "host" / (name + EXE)):
        if p.is_file():
            return str(p)
    raise Stop(f"The port's {name} is missing.", "In a development tree, build it first (see the port's README).")


def seven_zip():
    if TOOLS:
        for n in ("7zz", "7zr", "7za", "7z"):
            p = TOOLS / "7zip" / (n + EXE)
            if p.is_file():
                return str(p)
    for n in ("7zz", "7z", "7za", "7zr"):
        if shutil.which(n):
            return shutil.which(n)
    raise Stop("Cannot open .7z files here.", "Unpack the archive yourself and choose the disc image inside it.")


def memory_gb():
    try:
        if WINDOWS:
            import ctypes

            class M(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                            ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
            m = M()
            m.l = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 2**30
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / 2**20
    except Exception:
        pass
    return 8.0


def default_jobs():
    per_job = float(GAME.get("build", {}).get("memory_per_job_gb", 2.0))
    by_memory = max(1, int((memory_gb() - 1.5) // per_job))
    return max(1, min(os.cpu_count() or 2, by_memory))


def run(command, step, cwd=None, env=None, counter=None):
    """Run a command, its output into the log; counter(line) -> progress 0..1 or None."""
    say("> " + " ".join(str(c) for c in command))
    options = {"start_new_session": True} if not WINDOWS else {}
    p = subprocess.Popen([str(c) for c in command], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", **options)
    tail = []
    last = 0.0
    for line in p.stdout:
        line = line.rstrip()
        if LOG:
            LOG.write(line + "\n")
        tail.append(line)
        del tail[:-40]
        if counter:
            v = counter(line)
            if v is not None and time.time() - last > 0.5:
                progress(step, v)
                last = time.time()
        elif EVENTS is False:
            pass
    code = p.wait()
    if LOG:
        LOG.flush()
    if code:
        errors = [t for t in tail if "error" in t.lower()][-3:] or tail[-3:]
        raise Stop(f"{pathlib.Path(str(command[0])).stem} stopped with an error.", "\n".join(errors))


# ---- the steps ----

def sha1(data):
    return hashlib.sha1(data).hexdigest()


def edition_of(main_bytes):
    digest = sha1(main_bytes)
    for e in GAME["disc"]["accept"]:
        if e["sha1"].lower() == digest:
            return e
    return None


def step_disc(disc):
    """Returns ('iso', path) or ('folder', path) and the edition."""
    global DISC_STAMP
    if not disc:
        raise Stop("Choose your disc first.")
    path = pathlib.Path(disc).expanduser()
    if not path.exists():
        raise Stop("There is nothing at that path.", str(path))
    main = GAME["disc"]["main"]
    if path.is_dir():
        f = next((p for p in path.iterdir() if p.name.lower() == main.lower()), None)
        if not f:
            raise Stop(f"That folder has no {main}.", "Choose the folder the disc was unpacked into, or the disc image.")
        kind, src, data = "folder", path, f.read_bytes()
    else:
        if path.suffix.lower() == ".7z":
            out = WORK / "disc"
            marker = out / ".from"
            stamp = f"{path.resolve()}|{path.stat().st_size}|{int(path.stat().st_mtime)}"
            # carrying on after the game files were copied: the archive is not opened again
            done_from = WORK / "unpacked-from.txt"
            unpacked = TARGET / "game"
            main_file = next((p for p in unpacked.iterdir() if p.name.lower() == main.lower()), None) if unpacked.is_dir() else None
            card_marker = unpacked / ".builder-unpacked"
            if CARD_EXT and done_from.is_file() and done_from.read_text() == stamp and card_marker.is_file() \
                    and any(unpacked.glob("*" + CARD_EXT)):
                # the image is already on the card; the edition was checked when it was put there
                sha = card_marker.read_text().strip()
                edition = next((e for e in GAME["disc"]["accept"] if e["sha1"] == sha), None)
                main_saved = SOURCE / GAME["build"]["main_into"]
                if edition and main_saved.is_file() and sha1(main_saved.read_bytes()) == sha:
                    say(f"disc: {GAME['game']['name']} ({edition['edition']}), image already on the card from {path.name}")
                    progress("disc", 1.0, edition["edition"])
                    return "card", unpacked, main_saved.read_bytes(), edition
            if done_from.is_file() and done_from.read_text() == stamp and main_file and (unpacked / ".builder-unpacked").is_file():
                data = main_file.read_bytes()
                edition = edition_of(data)
                if edition:
                    say(f"disc: {GAME['game']['name']} ({edition['edition']}), already unpacked from {path.name}")
                    progress("disc", 1.0, edition["edition"])
                    return "folder", unpacked, data, edition
            isos = sorted(out.glob("*.iso")) if out.is_dir() else []
            if not (isos and marker.is_file() and marker.read_text() == stamp):
                shutil.rmtree(out, ignore_errors=True)
                out.mkdir(parents=True)
                say(f"opening {path.name}")
                progress("disc", 0.0, "opening the archive")
                run([seven_zip(), "x", "-y", "-bsp1", f"-o{out}", str(path)], "disc", counter=_seven_zip_percent)
                isos = sorted(out.rglob("*.iso"))
                if not isos:
                    raise Stop("There is no disc image (.iso) in that archive.")
                marker.write_text(stamp)
            DISC_STAMP = stamp
            path = isos[0]
        try:
            data = xiso.read_file(path, main)
        except (xiso.XisoError, OSError) as e:
            raise Stop("That file is not a disc this builder can read.", str(e))
        kind, src = "iso", path
    edition = edition_of(data)
    if not edition:
        names = ", ".join(e["edition"] for e in GAME["disc"]["accept"])
        raise Stop(f"This is not the supported disc of {GAME['game']['name']}.",
                   f"Its {main} has SHA-1 {sha1(data)}. Supported: {names}.")
    say(f"disc: {GAME['game']['name']} ({edition['edition']}), {main} SHA-1 {sha1(data)}")
    progress("disc", 1.0, edition["edition"])
    return kind, src, data, edition


def _seven_zip_percent(line):
    m = re.search(r"(\d+)%", line)
    return int(m.group(1)) / 100 if m else None


def step_unpack(kind, src, edition):
    marker = TARGET / "game" / ".builder-unpacked"
    if marker.is_file() and marker.read_text().strip() == edition["sha1"]:
        progress("unpack", 1.0, "already there")
        return
    dest = TARGET / "game"
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "card":
        progress("unpack", 1.0, "already there")
        return
    if kind == "iso" and ON_CARD == "cci":
        out = dest / (GAME["game"]["name"] + ".cci")
        for old in list(dest.glob("*.cci")) + list(dest.glob("*.iso")):
            old.unlink()
        def pct(line):
            m = re.match(r"progress (\d+)%", line)
            return int(m.group(1)) / 100 if m else None
        progress("unpack", 0.0, "compressing the disc image")
        run([host_tool("xiso_cci"), str(src), str(out)], "unpack", counter=pct)
        parts = sorted(dest.glob("*.cci"))
        total = sum(p.stat().st_size for p in parts)
        marker.write_text(edition["sha1"] + "\n")
        if DISC_STAMP:
            (WORK / "unpacked-from.txt").write_text(DISC_STAMP)
        say("disc image compressed to %.2f GB in %s" % (total / 1e9, ", ".join(p.name for p in parts)))
        if (WORK / "disc").is_dir():
            shutil.rmtree(WORK / "disc", ignore_errors=True)
        return
    if kind == "iso" and ON_CARD == "iso":
        # the image as it is: one file reads faster on the Switch than thousands
        out = dest / (GAME["game"]["name"] + ".iso")
        for old in dest.glob("*.iso"):
            if old != out and old.resolve() != src.resolve():
                old.unlink()
        if src.resolve() != out.resolve():
            if src.parent == WORK / "disc":
                shutil.move(str(src), str(out))  # taken out of a .7z: moved, not copied
                progress("unpack", 1.0)
            else:
                total, done = src.stat().st_size, 0
                with open(src, "rb") as fi, open(out, "wb") as fo:
                    while True:
                        chunk = fi.read(8 << 20)
                        if not chunk:
                            break
                        fo.write(chunk)
                        done += len(chunk)
                        progress("unpack", done / max(total, 1), "%.1f of %.1f GB" % (done / 1e9, total / 1e9))
        total = out.stat().st_size
        marker.write_text(edition["sha1"] + "\n")
        if DISC_STAMP:
            (WORK / "unpacked-from.txt").write_text(DISC_STAMP)
        say("disc image %.2f GB copied to %s" % (total / 1e9, out))
        if (WORK / "disc").is_dir():
            shutil.rmtree(WORK / "disc", ignore_errors=True)
        return
    if kind == "iso":
        def moved(done, total, name):
            progress("unpack", done / max(total, 1), "%.1f of %.1f GB" % (done / 1e9, total / 1e9))
        total = xiso.extract(src, dest, progress=moved)
    else:
        files = [p for p in src.rglob("*") if p.is_file()]
        total = sum(p.stat().st_size for p in files)
        done = 0
        for p in files:
            out = dest / p.relative_to(src)
            out.parent.mkdir(parents=True, exist_ok=True)
            if not (out.is_file() and out.stat().st_size == p.stat().st_size):
                shutil.copyfile(p, out)
            done += p.stat().st_size
            progress("unpack", done / max(total, 1), "%.1f of %.1f GB" % (done / 1e9, total / 1e9))
    marker.write_text(edition["sha1"] + "\n")
    if DISC_STAMP:
        (WORK / "unpacked-from.txt").write_text(DISC_STAMP)
    say("unpacked %.2f GB into %s" % (total / 1e9, dest))
    if kind == "iso" and src.parent == WORK / "disc":
        shutil.rmtree(WORK / "disc", ignore_errors=True)  # the image taken out of the .7z is not needed again


def devkitpro_dir():
    """The builder's own copy, or one the person already has installed (DEVKITPRO set, or C:\\devkitPro)."""
    return WORK / "devkitpro"


def step_toolchain():
    lock = HERE / "devkitpro.lock"
    into = devkitpro_dir()

    def moved(i, n, done, total):
        part = (done / total) if total else 0
        progress("toolchain", (i + part) / max(n, 1), f"package {min(i + 1, n)} of {n}")
    try:
        devkitpro.fetch(lock, "windows" if WINDOWS else "linux", into, log=say, progress=moved)
    except Exception as e:
        raise Stop("The Switch compiler could not be downloaded from devkitPro.",
                   f"Check the internet connection and press Build again. ({e})")
    devkitpro.pkg_config_placeholder(into, WINDOWS, tool("ninja"))
    if WINDOWS:
        devkitpro.adapt_for_native_windows(into)
    progress("toolchain", 1.0, "ready")
    return into


def plain(path):
    """True for a path every tool can take unquoted. devkitPro's CMake glue passes its own folder to the compiler
    without quotes (-specs=...), so one space, bracket or accented letter in it stops the build."""
    return re.fullmatch(r"[A-Za-z0-9_./\\:~+-]+", str(path)) is not None


def link_base():
    """A folder of this builder's own with a short, plain path, for the links below. A Windows user name often has
    a space in it, so the user's own folder is only the first choice."""
    name = GAME["game"]["short"]
    if WINDOWS:
        places = [pathlib.Path(os.environ[v]) / "nxrb" / name for v in ("LOCALAPPDATA", "ProgramData", "PUBLIC") if os.environ.get(v)]
    else:
        cache = pathlib.Path(os.environ.get("XDG_CACHE_HOME") or pathlib.Path.home() / ".cache")
        places = [cache / "nxrb" / name, pathlib.Path(f"/var/tmp/nxrb-{os.getuid()}") / name]
    for base in places:
        if not plain(base):
            continue
        try:
            base.mkdir(parents=True, exist_ok=True)
            if not WINDOWS and (base.stat().st_uid != os.getuid() or base.parent.stat().st_uid != os.getuid()):
                continue  # /var/tmp is shared: never build in a folder someone else made
            probe = base / ".write"
            probe.write_text("")
            probe.unlink()
            return base
        except OSError:
            continue
    return None


def link_to(link, folder):
    """Make link (a junction on Windows) point at folder; False when that cannot be done."""
    if os.path.lexists(link):
        try:
            if os.path.samefile(link, folder):
                return True
        except OSError:
            pass  # it points at a builder folder that is gone
        try:
            if WINDOWS:
                os.rmdir(link)  # removes the junction, not the files; refuses a real folder with files in it
            else:
                os.unlink(link)
        except OSError:
            return False
    if WINDOWS:
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folder)], capture_output=True)
    else:
        os.symlink(folder, link)
    try:
        return os.path.samefile(link, folder)
    except OSError:
        return False


def build_dirs(dkp):
    """(source, build, devkitPro, tools) as the compiler sees them. On Windows always, elsewhere when the bundle's own
    path is not plain, these are links in a short folder: that keeps spaces out of the compiler's command lines and
    the paths under Windows' old 260-character limit, wherever the bundle was unpacked."""
    direct = (SOURCE, WORK / "build", dkp, TOOLS)
    fine = all(plain(p) for p in direct if p)
    if fine and not WINDOWS:
        return direct
    base = link_base()
    if base:
        want = {"s": SOURCE, "d": dkp}
        if TOOLS:
            want["t"] = TOOLS
        if all([link_to(base / n, folder) for n, folder in want.items()]):
            return base / "s", base / "b", base / "d", (base / "t" if TOOLS else None)
    if fine:
        return direct
    example = "C:\\builder" if WINDOWS else "/home/you/builder"
    raise Stop("The Switch compiler cannot work from this folder.",
               f"Move the whole builder folder somewhere without spaces, brackets or accented letters in the path, "
               f"for example {example}, and press Build again. It is now in {ROOT}")


def fill(value, ctx):
    return str(value).format(**ctx)


def context(dkp, jobs):
    src, build, dkp, tools = build_dirs(dkp)

    def seen(name):  # the bundled tool, through the link
        p = pathlib.Path(tool(name))
        return str(tools / p.relative_to(TOOLS)) if TOOLS and p.is_relative_to(TOOLS) else str(p)
    return {"source": src.as_posix(), "build": build.as_posix(), "devkitpro": dkp.as_posix(), "jobs": jobs,
            "exe": EXE, "cmake": seen("cmake"), "ninja": seen("ninja"), "python": sys.executable,
            "target": TARGET.as_posix(), "work": WORK.as_posix()}


def toolchain_env(ctx):
    env = dict(os.environ)
    dkp = pathlib.Path(ctx["devkitpro"])
    env["DEVKITPRO"] = dkp.as_posix()
    env["DEVKITA64"] = (dkp / "devkitA64").as_posix()
    extra = [str(dkp / "tools" / "bin"), str(dkp / "devkitA64" / "bin")]
    if TOOLS:
        extra += [str(pathlib.Path(ctx[n]).parent) for n in ("ninja", "cmake")]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    return env


def step_recompile(main_bytes, edition, ctx):
    b = GAME["build"]
    into = SOURCE / b["main_into"]
    into.parent.mkdir(parents=True, exist_ok=True)
    if not into.is_file() or sha1(into.read_bytes()) != edition["sha1"]:
        into.write_bytes(main_bytes)
    out = SOURCE / b["generated"]
    stamp = out / ".builder-recompiled"
    config = SOURCE / b.get("recompile_config", "")
    key = edition["sha1"] + ":" + (hashlib.sha1(config.read_bytes()).hexdigest() if config.is_file() else "")
    if stamp.is_file() and stamp.read_text().strip() == key:
        progress("recompile", 1.0, "already done")
        return
    command = [fill(c, ctx) for c in b["recompile"]]
    command[0] = host_tool(command[0])
    progress("recompile", 0.05, "translating")
    seen = [0]

    def counter(line):
        seen[0] += 1
        return min(0.95, 0.05 + seen[0] / 400)
    run(command, "recompile", cwd=fill(b.get("recompile_cwd", "{source}"), ctx), counter=counter)
    out.mkdir(parents=True, exist_ok=True)
    stamp.write_text(key + "\n")
    progress("recompile", 1.0)


def step_compile(ctx):
    b = GAME["build"]
    env = toolchain_env(ctx)
    build = pathlib.Path(ctx["build"])
    configure = [fill(c, ctx) for c in b["configure"]]
    # the build folder can outlive the bundle that made it: only carry on in it for the same bundle and settings
    stamp = build / ".builder-configured"
    key = json.dumps([version(), str(SOURCE.resolve()), configure])
    if not (build / "build.ninja").is_file() or not stamp.is_file() or stamp.read_text(encoding="utf-8") != key:
        # also after a configure that stopped half way: its cache would make the next one fail the same way
        shutil.rmtree(build, ignore_errors=True)
        progress("compile", 0.0, "setting up")
        run(configure, "compile", env=env)
        stamp.write_text(key, encoding="utf-8")

    def counter(line):
        m = re.match(r"\[(\d+)/(\d+)\]", line)
        if m:
            done, total = int(m.group(1)), int(m.group(2))
            progress("compile", done / total, f"{done} of {total} files")
        return None
    run([fill(c, ctx) for c in b["compile"]], "compile", env=env, counter=counter)
    progress("compile", 1.0)


def step_finish(ctx, edition):
    b = GAME["build"]
    nro = pathlib.Path(fill(b["nro"], ctx))
    if not nro.is_file():
        raise Stop("The compiler did not make the program.", str(nro))
    TARGET.mkdir(parents=True, exist_ok=True)
    out = TARGET / GAME["game"]["nro"]
    shutil.copyfile(nro, out)
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    files = {}
    for p in sorted(TARGET.rglob("*")):
        if p.is_file() and not p.name.startswith(".builder"):
            files[p.relative_to(SD).as_posix()] = p.stat().st_size
    manifest = {"game": GAME["game"]["name"], "port": GAME["game"].get("port", ""), "version": version(),
                "edition": edition["edition"], "nro": out.relative_to(SD).as_posix(), "nro_sha256": digest,
                "built": time.strftime("%Y-%m-%d %H:%M"), "system": platform.system(), "files": files}
    (OUTPUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
    say(f"done: {out} ({out.stat().st_size / 1e6:.1f} MB, sha256 {digest[:16]})")
    progress("finish", 1.0)


def version():
    try:
        return json.loads((SOURCE.parent / "bundle.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return GAME["game"].get("version", "dev")


def glibc_too_old():
    """'' when fine; otherwise the version found. Windows and non-glibc systems pass."""
    if WINDOWS:
        return ""
    try:
        name, ver = os.confstr("CS_GNU_LIBC_VERSION").split()
        have = tuple(int(x) for x in ver.split(".")[:2])
    except (ValueError, OSError, AttributeError):
        return ""
    return ver if have < MIN_GLIBC else ""


def free_gb(path):
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free / 1e9


def build(disc, jobs):
    global LOG
    WORK.mkdir(parents=True, exist_ok=True)
    LOG = open(WORK / "build.log", "a", encoding="utf-8")
    say(f"\n=== {GAME['game']['name']} for Switch builder {version()}, {time.strftime('%Y-%m-%d %H:%M')}, "
        f"{platform.system()} {platform.machine()}, {os.cpu_count()} threads, {memory_gb():.0f} GB, {jobs} jobs")
    old = glibc_too_old()
    if old:
        msg = ("This Linux is too old for devkitPro's Switch compiler.",
               f"It needs glibc {MIN_GLIBC[0]}.{MIN_GLIBC[1]} or newer (Ubuntu 23.04 or later, Debian 12, Fedora 37, Arch, "
               f"SteamOS 3.5); this system has {old}. Use a newer Linux, or the Windows builder.")
        say(f"STOPPED: {msg[0]}\n{msg[1]}")
        event(t="step", id="disc", state="failed", message=msg[0], hint=msg[1])
        return 1
    if free_gb(WORK) < NEED_FREE_GB and not (TARGET / "game" / ".builder-unpacked").is_file():
        raise Stop("Not enough free disk space.", f"The build needs about {NEED_FREE_GB:.0f} GB free; this drive has "
                   f"{free_gb(WORK):.1f} GB.")
    state = {}

    def go(step, fn, *a):
        event(t="step", id=step, state="running")
        t = time.time()
        r = fn(*a)
        event(t="step", id=step, state="done", seconds=round(time.time() - t, 1))
        return r
    current = [None]
    try:
        for name, _ in STEPS:
            current[0] = name
            if name == "disc":
                state["disc"] = go(name, step_disc, disc)
            elif name == "unpack":
                kind, src, data, edition = state["disc"]
                go(name, step_unpack, kind, src, edition)
            elif name == "toolchain":
                state["dkp"] = go(name, step_toolchain)
                state["ctx"] = context(state["dkp"], jobs)
            elif name == "recompile":
                go(name, step_recompile, state["disc"][2], state["disc"][3], state["ctx"])
            elif name == "compile":
                go(name, step_compile, state["ctx"])
            elif name == "finish":
                go(name, step_finish, state["ctx"], state["disc"][3])
    except Stop as e:
        say(f"STOPPED: {e.message}\n{e.hint}")
        event(t="step", id=current[0], state="failed", message=e.message, hint=e.hint)
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # anything unexpected: the window shows it and the log has the trace
        import traceback
        say(traceback.format_exc())
        event(t="step", id=current[0], state="failed", message="Something unexpected went wrong.", hint=repr(e))
        return 1
    finally:
        LOG.close()
    return 0


def main():
    global EVENTS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--disc", "--iso", dest="disc", help="the disc image (.iso, or a .7z with one in it) or unpacked folder")
    ap.add_argument("--jobs", type=int, default=0, help="compiler jobs at once (default: by memory and cores)")
    ap.add_argument("--events", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("disc_pos", nargs="?", help=argparse.SUPPRESS)
    a = ap.parse_args()
    EVENTS = a.events
    return build(a.disc or a.disc_pos, a.jobs or default_jobs())


if __name__ == "__main__":
    sys.exit(main())
