#!/usr/bin/env python3
"""Copy the builder into a port: python3 tools/vendor.py PORT_REPO [--lock FILE]

Writes PORT_REPO/builder/ from this repository's builder/ folder. The port's own files there
are kept: game.toml (what the game is and how it builds), devkitpro.lock (which devkitPro
packages), and anything listed in game.toml's [package] keep. Run it again to update.
A new port gets example/game.toml to fill in.
"""
import argparse
import pathlib
import shutil
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parents[1]
OWN = {"game.toml", "devkitpro.lock"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port")
    ap.add_argument("--lock", help="a devkitpro.lock to put in (made with builder/devkitpro.py lock)")
    a = ap.parse_args()
    port = pathlib.Path(a.port).resolve()
    if not (port / ".git").exists():
        sys.exit(f"{port} is not a git repository")
    dest = port / "builder"
    dest.mkdir(exist_ok=True)
    src = HERE / "builder"
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if "__pycache__" in rel.parts or rel.name in OWN:
            continue
        out = dest / rel
        if item.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, out)
    if not (dest / "game.toml").exists():
        shutil.copy2(HERE / "example" / "game.toml", dest / "game.toml")
        print("builder/game.toml is new: fill it in for this game")
    if a.lock:
        shutil.copy2(a.lock, dest / "devkitpro.lock")
    if not (dest / "devkitpro.lock").exists():
        print("builder/devkitpro.lock is missing: make one with builder/devkitpro.py lock --packages ...")
    try:
        rev = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    except OSError:
        rev = ""
    (dest / "FRAMEWORK").write_text(f"nx-recomp-builder {rev or 'local'}\nhttps://github.com/brendongl/nx-recomp-builder\n"
                                   "Everything in this folder except game.toml and devkitpro.lock comes from there:\n"
                                   "change it there and run tools/vendor.py again.\n")
    gi = port / ".gitignore"
    lines = gi.read_text().splitlines() if gi.exists() else []
    for want in ("/builder-work/", "!/builder/"):
        if want not in lines:
            lines.append(want)
    gi.write_text("\n".join(lines) + "\n")
    print(f"builder copied into {dest}")


if __name__ == "__main__":
    main()
