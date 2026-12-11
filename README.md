# nx-recomp-builder

A one-click Windows and Linux builder for Nintendo Switch ports made by static recompilation. A
player downloads one archive, starts it, chooses their own disc, presses Build and gets the folder
to copy to their SD card. No Docker, no installer, no administrator rights, and no game files in
anything that is published.

Each port carries a copy of this builder in its own `builder/` folder, plus one file that describes
the game (`builder/game.toml`). Everything else is the same for every port.

## What the player sees

A page in their browser, served by the builder on their own computer (127.0.0.1, with a key only
that page was given):

1. **Your disc**: an `.iso`, a `.7z` with the `.iso` in it, or the unpacked folder. The edition is
   checked by the SHA-1 of the disc's main file (`default.xbe` for Xbox) before anything is built.
2. **Build**: six steps, each one resumable: check the disc, put the game on the card
   (the disc image as it is, or its files: `on_card` in game.toml), get the Switch compiler, translate
   the game code, compile, make the SD card folder.
3. **Put it on your Switch**: copy to the SD card (choose the drive), or send over Wi-Fi to an FTP
   server on the Switch (ftpd, sys-ftpd).

The same build runs in a terminal: `./build-<game>.sh --no-window --disc "Game.iso"`.

## Where the compiler comes from

devkitPro's devkitA64, libnx, deko3d and portlibs are **not** in the bundle. On the first build the
builder downloads exactly the package files listed in the port's `builder/devkitpro.lock` from
devkitPro's own server (pkg.devkitpro.org), checks each against its SHA-256, and unpacks them into
a private folder (`app/work/devkitpro`). The Windows packages are native Windows programs (they
need only `kernel32` and `msvcrt`), so they run from `cmd` without MSYS2. The Linux packages are built on
Debian 12 and need glibc 2.36 or newer (Ubuntu 23.04+, Fedora 37+, Arch, SteamOS 3.5+); the builder checks this
before it starts and says so on older systems.

The bundle carries the rest, for its own system: Python 3.14 (python-build-standalone), CMake,
Ninja, 7-Zip (to open `.7z` discs), the port's host tools (the recompiler), built static, and the
port's source at the packed commit.

## Adding it to a port

```
python3 ~/projects/nx-recomp-builder/tools/vendor.py ~/projects/<port>        # copies builder/, writes builder/game.toml to fill in
python3 <port>/builder/devkitpro.py lock --packages "devkita64-gcc=… libnx=… …" --out <port>/builder/devkitpro.lock
# fill in builder/game.toml, commit builder/, then pack:
python3 <port>/builder/package.py --os linux   --inputs inputs.json --out <dir> --archive
python3 <port>/builder/package.py --os windows --inputs inputs.json --out <dir> --archive
```

- **game.toml**: the game's name, SD folder and NRO name, the accepted disc editions (SHA-1 of the
  main file), the accent colour, the recompile, configure and compile commands (with placeholders
  such as `{source}`, `{build}`, `{devkitpro}`, `{jobs}`), the NRO's path, and the credits. See
  `example/game.toml`; `fuzionfrenzy-nx` has a complete one.
- **devkitpro.lock**: pin the versions the port was tested with (the Docker image's
  `dkp-pacman -Q`). devkitPro keeps old package files on its server, so a pinned lock keeps working.
- **inputs.json**: where the packing machine keeps Python, CMake, Ninja and 7-Zip for each system,
  and the host tools (or leave `host` out and set `LLVM_MINGW` to have the packer build them).
  `builder/package.py`'s docstring lists the keys.

Updating the builder in a port: run `tools/vendor.py` again. It keeps `game.toml` and
`devkitpro.lock`.

## Before a release

Build once from each archive with a real disc:

- Linux: unpack in a clean container (Ubuntu 24.04 with only `ca-certificates`; 22.04's glibc is too old for devkitPro) and run the
  launcher with `--no-window`. Compare the NRO's size with the port's own build.
- Windows: on Windows, or under Wine from a short path.
- Put one result on a console and start it.

Attach both archives to the port's GitHub release. The packer refuses to pack disc images, console
executables, NROs, `game/generated`, `game/assets` and other game-file types; check the archive
listing anyway.

## Files

| File | What it is |
|---|---|
| `builder/app.py` | the local page's server: disc choice, build, SD copy, FTP send |
| `builder/pipeline.py` | the build, driven by `game.toml`; runs alone with `--disc` |
| `builder/devkitpro.py` | devkitPro package lock and fetch |
| `builder/xiso.py` | original Xbox disc images (XDVDFS), xiso or full Redump layout |
| `builder/package.py` | makes the bundles |
| `builder/ui/` | the page (Chakra Petch, SIL OFL) |
| `tools/vendor.py` | copies `builder/` into a port |
| `example/game.toml` | the template |

Only original Xbox discs are read today (`xiso.py`). A port for another console adds a reader for
its disc format next to `xiso.py` and names it in `game.toml` (`[disc] system`).

## Licence

MIT (LICENSE). Ports that vendor it keep their own licence for everything else.
