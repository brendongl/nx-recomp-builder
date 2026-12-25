#!/usr/bin/env python3
"""The builder has to work from any folder: spaces, brackets and accents in its own path and in the user's.

    pip install cmake ninja && python tests/test_paths.py       (needs Python 3.14 or the zstd program, and a network)

Makes a small bundle around a hello-world program in such a folder, downloads the real Switch compiler into it and
compiles. No game files. First reported as fuzionfrenzy-nx issue 1.
"""
import importlib.util
import os
import pathlib
import shutil
import tempfile
import unittest

import cmake
import ninja

REPO = pathlib.Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
EXE = ".exe" if WINDOWS else ""

GAME = '''
[game]
name = "Path test"
short = "pathtest"
sd_folder = "switch/pathtest"
nro = "pathtest.nro"
version = "1"
[disc]
main = "x"
accept = []
[build]
main_into = "x"
generated = "x"
recompile = []
configure = ["{cmake}", "-S", "{source}/switch", "-B", "{build}", "-G", "Ninja", "-DCMAKE_MAKE_PROGRAM={ninja}",
             "-DCMAKE_TOOLCHAIN_FILE={devkitpro}/cmake/Switch.cmake", "-DCMAKE_BUILD_TYPE=Release"]
compile = ["{cmake}", "--build", "{build}", "-j", "{jobs}"]
nro = "{build}/hello.elf"
'''


def bundle(root):
    """A bundle as package.py lays it out, with a hello-world port."""
    app = root / "app"
    shutil.copytree(REPO / "builder", app / "source" / "builder", ignore=shutil.ignore_patterns("__pycache__"))
    (app / "source" / "builder" / "game.toml").write_text(GAME)
    shutil.copy(REPO / "tests" / "devkitpro.lock", app / "source" / "builder" / "devkitpro.lock")
    port = app / "source" / "switch"
    port.mkdir()
    (port / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\nproject(hello C CXX ASM)\n"
                                         "add_executable(hello main.cpp)\ntarget_link_libraries(hello PRIVATE nx)\n")
    (port / "main.cpp").write_text("#include <switch.h>\nint main() { consoleInit(NULL); consoleExit(NULL); return 0; }\n")
    data = pathlib.Path(cmake.CMAKE_DATA)
    for part in ("bin", "share"):
        shutil.copytree(data / part, app / "tools" / "cmake" / part)
    (app / "tools" / "ninja").mkdir()
    shutil.copy(pathlib.Path(ninja.BIN_DIR) / ("ninja" + EXE), app / "tools" / "ninja" / ("ninja" + EXE))
    (app / "bundle.json").write_text('{"version": "1"}')
    return app / "source" / "builder"


def load(builder):
    spec = importlib.util.spec_from_file_location("pipeline_under_test", builder / "pipeline.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Paths(unittest.TestCase):
    def setUp(self):
        # realpath: Windows runners put the temporary folder behind an 8.3 name
        self.tmp = pathlib.Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        user = self.tmp / "Some One é"
        user.mkdir()
        self.addCleanup(os.environ.update, dict(os.environ))
        os.environ["LOCALAPPDATA"] = os.environ["XDG_CACHE_HOME"] = str(user)

    def test_compiles_from_an_awkward_folder(self):
        p = load(bundle(self.tmp / "Video Games" / "Fuzion Frenzy (Xbox) é"))
        ctx = p.context(p.step_toolchain(), 2)
        for k in ("source", "build", "devkitpro", "cmake", "ninja"):
            self.assertTrue(p.plain(ctx[k]), f"{k}: {ctx[k]}")
        p.step_compile(ctx)
        elf = pathlib.Path(p.fill(p.GAME["build"]["nro"], ctx))
        self.assertEqual(elf.read_bytes()[:4], b"\x7fELF")
        p.step_compile(ctx)  # carrying on in the same folder works too

    def test_link_moves_on_when_the_old_folder_is_gone(self):
        p = load(bundle(self.tmp / "a"))
        old, new, link = self.tmp / "old one", self.tmp / "new one", self.tmp / "link"
        old.mkdir(), new.mkdir()
        (new / "keep").write_text("x")
        self.assertTrue(p.link_to(link, old))
        old.rmdir()  # the person deleted the old builder
        self.assertTrue(p.link_to(link, new))
        self.assertTrue((link / "keep").is_file())
        self.assertTrue(p.link_to(link, self.tmp))
        self.assertTrue((new / "keep").is_file(), "changing the link must not touch the files behind it")

    def test_a_real_folder_in_the_way_is_left_alone(self):
        p = load(bundle(self.tmp / "a"))
        real = self.tmp / "link"
        real.mkdir()
        (real / "keep").write_text("x")
        self.assertFalse(p.link_to(real, self.tmp / "a"))
        self.assertTrue((real / "keep").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
