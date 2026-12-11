#!/usr/bin/env python3
"""Pack the builder bundle for one system, from a port repository.

    python3 builder/package.py --os linux|windows --inputs inputs.json --out DIR [--archive]

Run from the port repository (this file is its builder/package.py). inputs.json says where the
packing machine keeps the per-system parts:

    {"python":  {"linux": DIR, "windows": DIR},    python-build-standalone 3.14 install_only (has zstd)
     "cmake":   {"linux": DIR, "windows": DIR},    an unpacked CMake release (bin/, share/)
     "ninja":   {"linux": FILE, "windows": FILE},  the ninja executable
     "7zip":    {"linux": FILE, "windows": FILE},  7zzs (Linux) / 7zr.exe (Windows), to open .7z discs
     "host":    {"linux": DIR, "windows": DIR}}    the port's host tools (game.toml [package] host_tools)

The bundle never contains game data: only files git tracks plus the folders game.toml's
[package] extra names, and the packer stops on anything that looks like a game file.
"""
import argparse
import fnmatch
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import time
import tomllib
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
PORT = HERE.parent
GAME = tomllib.loads((HERE / "game.toml").read_text(encoding="utf-8"))
# disc images, console executables and archives of them, game asset containers, saves
FORBIDDEN = {".iso", ".xiso", ".xbe", ".xex", ".zro", ".xbx", ".xmv", ".xwb", ".xsb", ".wma", ".bik", ".nro", ".nso", ".nsp",
             ".xci", ".nca", ".7z", ".rar", ".cso", ".gcm", ".rvz", ".wbfs", ".sav"}
FORBIDDEN_DIRS = ("game/generated", "game/assets", "builder-work", "build", "out")


class PackError(SystemExit):
    pass


def git(*a):
    return subprocess.run(["git", "-C", str(PORT), *a], capture_output=True, text=True, check=True).stdout


def check_name(rel):
    p = pathlib.PurePosixPath(rel)
    if p.suffix.lower() in FORBIDDEN:
        raise PackError(f"refusing to pack {rel}: {p.suffix} is a game file type")
    for d in FORBIDDEN_DIRS:
        if rel == d or rel.startswith(d + "/"):
            raise PackError(f"refusing to pack {rel}: {d}/ holds game content or build output")


def source_files():
    tracked = [l for l in git("ls-files", "-z").split("\0") if l]
    out = []
    for rel in tracked:
        if (PORT / rel).is_file():
            check_name(rel)
            out.append(rel)
    pkg = GAME.get("package", {})
    excludes = pkg.get("exclude", [])
    for extra in pkg.get("extra", []):
        base = PORT / extra
        if not base.is_dir():
            raise PackError(f"{extra}/ is missing on this machine; the port's README says how to make it")
        for f in base.rglob("*"):
            rel = f.relative_to(PORT).as_posix()
            if any(fnmatch.fnmatch(rel, e) or fnmatch.fnmatch(rel, e + "/*") for e in excludes):
                continue
            if "/.git/" in rel + "/" or f.is_dir():
                continue
            if f.is_symlink() and not f.exists():
                continue
            check_name(rel)
            out.append(rel)
    return sorted(set(out))


def copy_tree(src, dst):
    src, dst = pathlib.Path(src), pathlib.Path(dst)
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return
    shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "doc", "man", "test", "tests", "idlelib",
                                                  "turtledemo", "ensurepip"))


LINUX_LAUNCHER = """#!/bin/sh
# {name} for Switch builder: opens the builder's page in your browser.
# Drag your disc onto this file, or start it and choose the disc on the page.
# Terminal only: ./{script} --no-window --disc "your disc.iso"
cd "$(dirname "$0")" || exit 1
exec ./app/python/bin/python3 -I app/source/builder/app.py "$@"
"""

WINDOWS_LAUNCHER = """@echo off
rem {name} for Switch builder: opens the builder's page in your browser.
rem Drag your disc onto this file, or start it and choose the disc on the page.
cd /d "%~dp0"
"app\\python\\python.exe" -I "app\\source\\builder\\app.py" %*
if errorlevel 1 pause
"""

README = """{name} for Switch: builder {version}
{rule}

This turns your own {system} disc of {name} into a folder for your Switch's SD card.
No game files come with it, and nothing from your disc leaves your computer.

1. Start it: {start}
   Your browser opens the builder's page (a page on this computer only).
2. Choose your disc: the disc image (.iso), a .7z with the image in it, or the folder
   it was unpacked into. Supported: {editions}.
3. Press Build. The first build downloads devkitPro's Switch compiler from devkitPro
   (about 120 MB, once), translates the game code and compiles it. Allow 15 to 45 minutes
   and about {free} GB of free space. You can stop and carry on later.
4. Copy the result to the SD card from the page (or send it over Wi-Fi to an FTP server
   on the Switch). It goes to {sd}/ on the card.
5. {launch}

Needs: a Switch that runs homebrew; Windows 10/11, or a 64-bit Linux with glibc 2.36 or\nnewer (Ubuntu 23.04+, Debian 12+, Fedora 37+, Arch, SteamOS 3.5+): devkitPro's compiler needs it.
Problems: the page has a "save the whole log" link; attach that log to an issue at
{repo}/issues

Source of everything here: {repo} (commit {commit}).
The builder itself: https://github.com/brendongl/nx-recomp-builder
Licences: LICENSE.txt and THIRD-PARTY.txt.
"""

THIRD_PARTY = """Parts of this bundle and where they come from

- The port's source (app/source): {repo} at commit {commit}, under its own licences
  (LICENSE.txt; third_party/ keeps each project's licence file).
- Python {pyver} (app/python): python-build-standalone, https://github.com/astral-sh/python-build-standalone
  (Python Software Foundation License; the bundled libraries' licences are in app/python).
- CMake (app/tools/cmake): https://cmake.org, BSD 3-Clause (app/tools/cmake/share/cmake-*/Copyright.txt).
- Ninja (app/tools/ninja): https://ninja-build.org, Apache License 2.0.
- 7-Zip (app/tools/7zip): https://www.7-zip.org by Igor Pavlov, GNU LGPL (with unRAR restriction; not used here).
- The port's host tools (app/tools/host): built from app/source by the packer; libraries compiled into them
  keep their licence files in app/source (for example LZ4, BSD 2-Clause, in tools/host/lz4).
- Chakra Petch font (the builder page): SIL Open Font License 1.1 (app/source/builder/ui/fonts).

Downloaded on first build, not included: devkitPro's devkitA64, libnx, deko3d and portlibs, from
https://pkg.devkitpro.org (GPL for the compiler, ISC/zlib/BSD for the libraries), exactly the files
named in app/source/builder/devkitpro.lock, each checked against its SHA-256.
"""


def build_host_tools(system, out):
    """The port's host tools, static, for this system. Linux: clang -static; Windows: llvm-mingw (LLVM_MINGW)."""
    pkg = GAME.get("package", {})
    src = PORT / pkg.get("host_cmake", "tools/host")
    bdir = PORT / "builder-work" / f"host-{system}"
    args = ["cmake", "-S", str(src), "-B", str(bdir), "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
            "-DTHIRD_PARTY=" + str(PORT / "third_party"), "-DCMAKE_EXE_LINKER_FLAGS=-static"]
    if system == "linux":
        args += ["-DCMAKE_C_COMPILER=" + os.environ.get("CC", "clang"), "-DCMAKE_CXX_COMPILER=" + os.environ.get("CXX", "clang++")]
    else:
        m = os.environ.get("LLVM_MINGW")
        if not m:
            raise PackError("set LLVM_MINGW to an llvm-mingw folder to build the Windows host tools")
        args += ["-DCMAKE_SYSTEM_NAME=Windows", f"-DCMAKE_C_COMPILER={m}/bin/x86_64-w64-mingw32-clang",
                 f"-DCMAKE_CXX_COMPILER={m}/bin/x86_64-w64-mingw32-clang++"]
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
    tools = pkg.get("host_tools", [])
    subprocess.run(["cmake", "--build", str(bdir), "--target", *tools], check=True, stdout=subprocess.DEVNULL)
    out.mkdir(parents=True, exist_ok=True)
    for t in tools:
        name = t + (".exe" if system == "windows" else "")
        shutil.copy2(bdir / name, out / name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--os", choices=("linux", "windows"), required=True)
    ap.add_argument("--inputs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--archive", action="store_true")
    ap.add_argument("--version", help="default: game.toml's version")
    a = ap.parse_args()
    if git("status", "--porcelain", "--untracked-files=no").strip():
        print("note: the port has uncommitted changes; the bundle takes the files as they are on disk", file=sys.stderr)
    inputs = json.loads(pathlib.Path(a.inputs).read_text())
    g = GAME["game"]
    version = a.version or g["version"]
    commit = git("rev-parse", "--short=12", "HEAD").strip()
    name = f"{g['port']}-builder-{version}-{a.os}"
    out = pathlib.Path(a.out).resolve() / name
    if out.exists():
        shutil.rmtree(out)
    app = out / "app"
    files = source_files()
    print(f"{len(files)} source files")
    for rel in files:
        d = app / "source" / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PORT / rel, d, follow_symlinks=True)
    (app / "bundle.json").write_text(json.dumps({"version": version, "commit": commit, "os": a.os, "packed": time.strftime("%Y-%m-%d"),
                                                 "game": g["name"]}, indent=1))
    copy_tree(inputs["python"][a.os], app / "python")
    copy_tree(inputs["cmake"][a.os], app / "tools" / "cmake")
    exe = ".exe" if a.os == "windows" else ""
    copy_tree(inputs["ninja"][a.os], app / "tools" / "ninja" / ("ninja" + exe))
    copy_tree(inputs["7zip"][a.os], app / "tools" / "7zip" / (("7zr" if a.os == "windows" else "7zz") + exe))
    host = inputs.get("host", {}).get(a.os)
    if host:
        copy_tree(host, app / "tools" / "host")
    else:
        build_host_tools(a.os, app / "tools" / "host")
    for f in (app / "tools").rglob("*"):
        if f.is_file() and a.os == "linux" and (f.parent.name in ("bin", "host", "ninja", "7zip")):
            f.chmod(0o755)
    pyver = "3"
    for cand in (app / "python" / "bin").glob("python3.*") if a.os == "linux" else []:
        pyver = cand.name.replace("python", "")
    fields = dict(name=g["name"], version=version, system=GAME["disc"].get("system", ""),
                  editions=", ".join(e["edition"] for e in GAME["disc"]["accept"]), free=int(GAME["build"].get("need_free_gb", 8)),
                  sd=g["sd_folder"], repo=g.get("repo", ""), commit=commit, pyver=pyver,
                  launch=GAME.get("credits", {}).get("launch") or "On the Switch, start it from the homebrew menu.")
    script = f"build-{g['short']}.sh"
    if a.os == "linux":
        (out / script).write_text(LINUX_LAUNCHER.format(name=g["name"], script=script))
        (out / script).chmod(0o755)
        fields["start"] = f"double-click {script} (or run it from a terminal)."
    else:
        script = f"Build {g['name']} for Switch.cmd"
        (out / script).write_text(WINDOWS_LAUNCHER.format(name=g["name"]).replace("\n", "\r\n"))
        fields["start"] = f'double-click "{script}".'
    fields["rule"] = "=" * len(f"{g['name']} for Switch: builder {version}")
    readme = README.format(**fields)
    (out / "README.txt").write_text(readme.replace("\n", "\r\n") if a.os == "windows" else readme)
    lic = PORT / "LICENSE"
    if lic.is_file():
        shutil.copy2(lic, out / "LICENSE.txt")
    (out / "THIRD-PARTY.txt").write_text(THIRD_PARTY.format(**fields))
    # last look: nothing in the whole bundle may be a game file
    for f in out.rglob("*"):
        if f.is_file():
            rel = f.relative_to(out).as_posix()
            if rel.startswith("app/source/"):
                check_name(rel[len("app/source/"):])
            elif pathlib.PurePosixPath(rel).suffix.lower() in FORBIDDEN - {".7z"}:
                raise PackError(f"refusing to pack {rel}")
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"bundle {out} ({size / 1e6:.0f} MB unpacked)")
    if a.archive:
        if a.os == "linux":
            arc = out.with_name(name + ".tar.xz")
            with tarfile.open(arc, "w:xz", preset=6) as t:
                t.add(out, arcname=name)
        else:
            arc = out.with_name(name + ".zip")
            with zipfile.ZipFile(arc, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
                for f in sorted(out.rglob("*")):
                    if f.is_file():
                        z.write(f, f"{name}/{f.relative_to(out).as_posix()}")
        print(f"archive {arc} ({arc.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
