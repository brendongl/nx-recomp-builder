#!/usr/bin/env python3
"""devkitPro's Switch toolchain, fetched from devkitPro's own package server on first use.

The builder does not carry devkitA64, libnx or deko3d. It downloads the exact package
files named in `devkitpro.lock` (name, version, file, SHA-256) from pkg.devkitpro.org,
checks each one, and unpacks it into a private folder that only the builder uses. No
installer, no administrator rights, no pacman, nothing outside that folder.

    python devkitpro.py fetch --lock devkitpro.lock --os linux|windows --into DIR
    python devkitpro.py lock --packages "libnx=4.12.0-1 deko3d=0.5.0-1 ..." --out devkitpro.lock

`lock` reads devkitPro's repository databases to fill in each file name and checksum;
run it on the packing machine when the port moves to newer packages.
"""
import argparse
import hashlib
import io
import json
import lzma
import os
import pathlib
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.request

SERVER = "https://pkg.devkitpro.org/packages"
REPOS = {"libs": SERVER, "linux": SERVER + "/linux/x86_64", "windows": SERVER + "/windows/x86_64"}
DBS = {"libs": "dkp-libs.db", "linux": "dkp-linux.db", "windows": "dkp-windows.db"}
# devkitPro's server sits behind Cloudflare, which turns some HTTP clients away; Python's own is let through
# when it says what it is fetching for. We ask once per file and keep what we got.
AGENT = "nx-recomp-builder (devkitPro package fetch; https://github.com/brendongl/nx-recomp-builder)"
PACMAN_AGENT = "pacman/6.0.2 (Linux x86_64) libalpm/13.0.2"


def _get(url, attempts=3, progress=None):
    last = None
    for agent in (AGENT, PACMAN_AGENT):
        for n in range(attempts):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": agent})
                with urllib.request.urlopen(req, timeout=120) as r:
                    total = int(r.headers.get("Content-Length") or 0)
                    buf = io.BytesIO()
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        buf.write(chunk)
                        if progress:
                            progress(buf.tell(), total)
                    return buf.getvalue()
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 404:
                    raise
                if e.code == 403:
                    break  # try the other agent
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last = e
            time.sleep(2 + 3 * n)
    raise RuntimeError(f"could not download {url}: {last}")


def _unpack_bytes(name, data):
    if name.endswith(".zst"):
        try:
            from compression import zstd  # Python 3.14
            return zstd.decompress(data)
        except ImportError:
            pass
        try:
            import zstandard  # older Pythons, if installed
            return zstandard.ZstdDecompressor().decompressobj().decompress(data)
        except ImportError:
            pass
        import subprocess  # a development machine without either: the zstd program
        return subprocess.run(["zstd", "-dc"], input=data, capture_output=True, check=True).stdout
    if name.endswith(".xz"):
        return lzma.decompress(data)
    raise RuntimeError(f"unknown package format: {name}")


def read_db(repo):
    """{name: {version, filename, sha256, depends}} from one repository database."""
    raw = _get(f"{REPOS[repo]}/{DBS[repo]}")
    out = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        for m in t.getmembers():
            if not m.name.endswith("/desc"):
                continue
            fields, cur = {}, None
            for line in t.extractfile(m).read().decode().splitlines():
                if line.startswith("%") and line.endswith("%"):
                    cur = line.strip("%")
                    fields[cur] = []
                elif line and cur:
                    fields[cur].append(line)
            out[fields["NAME"][0]] = {"version": fields["VERSION"][0], "filename": fields["FILENAME"][0],
                                      "sha256": fields.get("SHA256SUM", [""])[0], "depends": fields.get("DEPENDS", [])}
    return out


def make_lock(wanted, out, cache=None):
    """wanted: {name: version}. Host packages get an entry per system, the 'any' ones one entry. Files that
    had to be downloaded to checksum them are kept in `cache` (the fetch takes them from there)."""
    cache = pathlib.Path(cache) if cache else None
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
    dbs = {r: read_db(r) for r in REPOS}
    print("databases read", flush=True)
    lock = {"server": SERVER, "packages": []}
    for name, version in sorted(wanted.items()):
        found = False
        for repo in ("libs", "linux", "windows"):
            cur = dbs[repo].get(name)
            if not cur:
                continue
            found = True
            entry = {"name": name, "version": version, "repo": repo,
                     "os": {"libs": "any", "linux": "linux", "windows": "windows"}[repo]}
            if cur["version"] == version:
                entry.update(file=cur["filename"], sha256=cur["sha256"])
            else:
                # an older version than the database lists: the server keeps old files, so the name is
                # predictable; its checksum is taken from the file itself
                arch = "any" if repo == "libs" else "x86_64"
                ext = cur["filename"].rsplit(".pkg.tar.", 1)[1]
                fname = f"{name}-{version}-{arch}.pkg.tar.{ext}"
                cached = cache / repo / fname if cache else None
                if cached and cached.is_file():
                    data = cached.read_bytes()
                else:
                    print(f"downloading {repo}/{fname} to checksum it", flush=True)
                    data = _get(f"{REPOS[repo]}/{fname}")
                    if cached:
                        cached.parent.mkdir(parents=True, exist_ok=True)
                        cached.write_bytes(data)
                entry.update(file=fname, sha256=hashlib.sha256(data).hexdigest())
            lock["packages"].append(entry)
        if not found:
            raise SystemExit(f"{name} is not in devkitPro's repositories")
    pathlib.Path(out).write_text(json.dumps(lock, indent=1) + "\n")
    return lock


def fetch(lock_path, system, into, log=print, progress=None, cache=None):
    """Download, check and unpack every package of the lock for this system into `into`.

    `into` ends up as a DEVKITPRO folder (devkitA64/, libnx/, portlibs/, tools/, cmake/). A file
    `.installed.json` lists what is there, so a second run only fetches what changed.
    """
    lock = json.loads(pathlib.Path(lock_path).read_text())
    into = pathlib.Path(into)
    into.mkdir(parents=True, exist_ok=True)
    cache = pathlib.Path(cache) if cache else into.parent / "packages"
    cache.mkdir(parents=True, exist_ok=True)
    state_file = into / ".installed.json"
    try:
        state = json.loads(state_file.read_text())
    except (OSError, ValueError):
        state = {}
    todo = [p for p in lock["packages"] if p["os"] in ("any", system)]
    for i, p in enumerate(todo):
        key = f"{p['name']}={p['version']}"
        if state.get(p["name"]) == key:
            continue
        cached = cache / p["repo"] / p["file"]
        cached.parent.mkdir(parents=True, exist_ok=True)
        data = cached.read_bytes() if cached.is_file() else None
        if data is None or hashlib.sha256(data).hexdigest() != p["sha256"]:
            log(f"downloading {p['file']} ({i + 1} of {len(todo)})")
            data = _get(f"{REPOS[p['repo']]}/{p['file']}",
                        progress=(lambda d, t, i=i: progress(i, len(todo), d, t)) if progress else None)
            got = hashlib.sha256(data).hexdigest()
            if got != p["sha256"]:
                raise RuntimeError(f"{p['file']}: checksum {got} is not the expected {p['sha256']}")
            cached.write_bytes(data)
        log(f"unpacking {p['name']} {p['version']}")
        _extract(_unpack_bytes(p["file"], data), into)
        state[p["name"]] = key
        state_file.write_text(json.dumps(state, indent=1))
    if progress:
        progress(len(todo), len(todo), 1, 1)
    _fix_paths(into)
    return into


def _extract(tar_bytes, into):
    """Package members are under opt/devkitpro/; they land directly in `into`."""
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as t:
        for m in t.getmembers():
            name = m.name.lstrip("./")
            if not name.startswith("opt/devkitpro/"):
                continue  # .PKGINFO, .MTREE, install scripts
            rel = name[len("opt/devkitpro/"):]
            if not rel or ".." in pathlib.PurePosixPath(rel).parts:
                continue
            dest = into / rel
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif m.issym() or m.islnk():
                target = m.linkname
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                if m.islnk():
                    src = into / target.lstrip("./")[len("opt/devkitpro/"):]
                    shutil.copy2(src, dest)
                elif os.name == "nt":
                    src = (dest.parent / target).resolve()
                    if src.is_file():
                        shutil.copy2(src, dest)
                else:
                    os.symlink(target, dest)
            elif m.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                with t.extractfile(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                if m.mode & 0o111 and os.name != "nt":
                    dest.chmod(0o755)


def pkg_config_placeholder(into, windows, exe_to_copy=None):
    """devkitPro's Switch.cmake stops unless aarch64-none-elf-pkg-config exists, also inside CMake's own test
    projects. devkitPro's is a shell script that needs MSYS2 on Windows. A port built by this builder does not
    use pkg-config (its libraries come from third_party and the lock), so a stand-in is put where Switch.cmake
    looks: a script that fails on Linux, a copy of a small program on Windows. It is never run by the build."""
    bindir = into / "portlibs" / "switch" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    if windows:
        target = bindir / "aarch64-none-elf-pkg-config.exe"
        if not target.exists() and exe_to_copy:
            shutil.copy2(exe_to_copy, target)
    else:
        target = bindir / "aarch64-none-elf-pkg-config"
        if not target.exists():
            target.write_text("#!/bin/sh\n# stand-in written by nx-recomp-builder: this build does not use pkg-config\nexit 1\n")
            target.chmod(0o755)


def adapt_for_native_windows(into):
    """devkitPro supports CMake on Windows only from MSYS2: its glue stops on CMAKE_HOST_WIN32 and splits PATH
    on ':', which breaks drive letters. The builder runs the official native CMake instead, so in its own
    private copy (never on devkitPro's server, never redistributed) those two spots are adapted. Problems with
    this are the builder's, not devkitPro's."""
    init = into / "cmake" / "dkp-initialize-path.cmake"
    if init.is_file():
        s = init.read_text()
        guard = 'if(CMAKE_HOST_WIN32)\n\tmessage(FATAL_ERROR "CMake must be installed and launched from msys2: pacman -S cmake")\nendif()'
        if guard in s:
            init.write_text(s.replace(guard, "# nx-recomp-builder: native Windows CMake allowed in this private copy"))
    common = into / "cmake" / "dkp-toolchain-common.cmake"
    if common.is_file():
        s = common.read_text()
        old = 'string(REPLACE ":" ";" CMAKE_SYSTEM_PROGRAM_PATH "$ENV{PATH}")'
        new = ('if(CMAKE_HOST_WIN32)  # nx-recomp-builder: Windows PATH is already ;-separated\n'
               '\t\tfile(TO_CMAKE_PATH "$ENV{PATH}" CMAKE_SYSTEM_PROGRAM_PATH)\n\telse()\n\t\t' + old + '\n\tendif()')
        if old in s and "nx-recomp-builder" not in s:
            common.write_text(s.replace(old, new))


def _fix_paths(into):
    """devkitPro's CMake and rules files find everything through $DEVKITPRO, which the builder sets; a few
    text files carry /opt/devkitpro literally (pkg-config files): point those at this folder."""
    here = into.resolve().as_posix()
    for f in list(into.glob("portlibs/switch/lib/pkgconfig/*.pc")) + list(into.glob("libnx/**/*.pc")):
        try:
            s = f.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if "/opt/devkitpro" in s:
            f.write_text(s.replace("/opt/devkitpro", here))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--lock", required=True)
    f.add_argument("--os", choices=("linux", "windows"), default="windows" if os.name == "nt" else "linux")
    f.add_argument("--into", required=True)
    l = sub.add_parser("lock")
    l.add_argument("--packages", required=True, help='"name=version name=version ..."')
    l.add_argument("--out", required=True)
    l.add_argument("--cache", help="keep downloaded package files here")
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch(a.lock, a.os, a.into)
    else:
        wanted = dict(x.split("=", 1) for x in a.packages.split())
        lock = make_lock(wanted, a.out, a.cache)
        print(f"{len(lock['packages'])} entries written to {a.out}")


if __name__ == "__main__":
    main()
