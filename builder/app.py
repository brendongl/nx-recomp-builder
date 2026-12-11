#!/usr/bin/env python3
"""The builder's window: a page in your browser, served from this computer only.

    python app.py [disc]                 open the window
    python app.py --no-window --disc X   build in the terminal instead (pipeline.py)

The page talks to this program over 127.0.0.1 with a key only it was given. Nothing is sent
anywhere except what the page says: devkitPro's compiler packages, downloaded from devkitPro,
and the copy to the Switch address you type.
"""
import argparse
import ftplib
import http.server
import json
import os
import pathlib
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pipeline  # noqa: E402

UI = HERE / "ui"
GAME = pipeline.GAME
KEY = secrets.token_urlsafe(18)
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".woff2": "font/woff2", ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}
FTP_PORTS = (5000, 21)


def public_game():
    g = GAME["game"]
    theme = GAME.get("theme", {})
    return {"name": g["name"], "short": g["short"], "port": g.get("port", ""), "repo": g.get("repo", ""),
            "sd_folder": pipeline.SD_FOLDER, "nro": g["nro"], "disc_system": GAME["disc"].get("system", ""),
            "disc_main": GAME["disc"]["main"], "editions": [e["edition"] for e in GAME["disc"]["accept"]],
            "accent": theme.get("accent", "#ff8a1f"), "accent_ink": theme.get("accent_ink", "#1a1206"),
            "credits": GAME.get("credits", {}).get("text", ""), "launch": GAME.get("credits", {}).get("launch", "")}


class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.saved = self.load()
        self.disc = self.saved.get("disc", "")
        self.disc_note = {}
        self.steps = [{"id": n, "title": t, "state": "waiting", "progress": None, "note": "", "seconds": None}
                      for n, t in pipeline.STEPS]
        self.build = {"state": "idle", "started": None, "ended": None, "message": "", "hint": ""}
        self.copy = {"state": "idle", "dest": self.saved.get("dest", ""), "done": 0, "total": 0, "file": "",
                     "message": "", "hint": ""}
        self.send = {"state": "idle", "host": self.saved.get("host", ""), "port": self.saved.get("port", ""),
                     "user": self.saved.get("user", ""), "sent": 0, "total": 0, "file": "", "message": "", "hint": ""}
        self.result = None
        self.log = []
        self.busy_dialog = False
        self.process = None
        self.last_seen = time.time()
        self.find_result()

    def load(self):
        try:
            return json.loads((pipeline.WORK / "window.json").read_text())
        except (OSError, ValueError):
            return {}

    def save(self):
        pipeline.WORK.mkdir(parents=True, exist_ok=True)
        (pipeline.WORK / "window.json").write_text(json.dumps(
            {"disc": self.disc, "dest": self.copy["dest"], "host": self.send["host"], "port": self.send["port"],
             "user": self.send["user"]}))

    def find_result(self):
        try:
            m = json.loads((pipeline.OUTPUT / "manifest.json").read_text())
            self.result = {"folder": str(pipeline.SD), "bytes": sum(m["files"].values()), "files": len(m["files"]),
                           "nro": m["nro"], "sha": m["nro_sha256"][:12], "edition": m["edition"], "built": m["built"]}
        except (OSError, ValueError, KeyError):
            self.result = None

    def snapshot(self):
        with self.lock:
            return {"version": pipeline.version(), "game": public_game(), "disc": self.disc, "disc_note": self.disc_note,
                    "steps": self.steps, "build": self.build, "copy": self.copy, "send": self.send,
                    "result": self.result, "log": self.log[-200:], "jobs": pipeline.default_jobs(),
                    "system": "windows" if os.name == "nt" else "linux", "need_free_gb": pipeline.NEED_FREE_GB,
                    "can_browse": can_browse(), "now": time.time()}


STATE = None


# ---- dialogs ----

def can_browse():
    if os.name == "nt":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and bool(
        shutil.which("zenity") or shutil.which("kdialog"))


def browse(kind):
    """kind: 'disc' (a file), 'folder' (an unpacked disc) or 'sd' (where the SD card is). '' if closed."""
    titles = {"disc": f"Choose your {GAME['game']['name']} disc image", "folder": "Choose the unpacked disc folder",
              "sd": "Choose your SD card (or the folder to copy into)"}
    title = titles[kind]
    want_dir = kind != "disc"
    if os.name == "nt":
        if want_dir:
            snippet = ("import sys,tkinter;from tkinter import filedialog;r=tkinter.Tk();r.withdraw();"
                       "r.attributes('-topmost',True);p=filedialog.askdirectory(parent=r,title=sys.argv[1]);"
                       "sys.stdout.buffer.write(p.encode('utf-8'))")
        else:
            snippet = ("import sys,tkinter;from tkinter import filedialog;r=tkinter.Tk();r.withdraw();"
                       "r.attributes('-topmost',True);p=filedialog.askopenfilename(parent=r,title=sys.argv[1],"
                       "filetypes=[('Disc images','*.iso *.7z'),('All files','*.*')]);"
                       "sys.stdout.buffer.write(p.encode('utf-8'))")
        done = subprocess.run([sys.executable, "-c", snippet, title], capture_output=True)
        if done.returncode == 0:
            return done.stdout.decode("utf-8", "replace").strip().replace("/", "\\")
        if want_dir:
            script = ("Add-Type -AssemblyName System.Windows.Forms;$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
                      "$d.Description='%s';if($d.ShowDialog() -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                      "$d.SelectedPath}" % title)
        else:
            script = ("Add-Type -AssemblyName System.Windows.Forms;$d=New-Object System.Windows.Forms.OpenFileDialog;"
                      "$d.Title='%s';$d.Filter='Disc images (*.iso;*.7z)|*.iso;*.7z|All files (*.*)|*.*';"
                      "if($d.ShowDialog() -eq 'OK'){[Console]::OutputEncoding=[Text.Encoding]::UTF8;$d.FileName}" % title)
        done = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        return done.stdout.strip()
    if shutil.which("zenity"):
        command = ["zenity", "--file-selection", "--title=" + title]
        command += ["--directory"] if want_dir else ["--file-filter=Disc images | *.iso *.ISO *.7z", "--file-filter=All files | *"]
    elif want_dir:
        command = ["kdialog", "--title", title, "--getexistingdirectory", str(pathlib.Path.home())]
    else:
        command = ["kdialog", "--title", title, "--getopenfilename", str(pathlib.Path.home()), "*.iso *.ISO *.7z|Disc images"]
    return subprocess.run(command, capture_output=True, text=True).stdout.strip()


def look_at_disc(path):
    path = path.strip().strip('"')
    if not path:
        return {"ok": False, "text": ""}
    p = pathlib.Path(path).expanduser()
    if not p.exists():
        return {"ok": False, "text": "Nothing is at that path."}
    main = GAME["disc"]["main"]
    if p.is_dir():
        if any(c.name.lower() == main.lower() for c in p.iterdir()):
            return {"ok": True, "text": f"An unpacked disc folder with {main}. The build checks the edition."}
        return {"ok": False, "text": f"That folder has no {main}. Choose the disc image, or the folder the disc was unpacked into."}
    size = p.stat().st_size
    suffix = p.suffix.lower()
    if suffix in (".zip", ".rar"):
        return {"ok": False, "text": "Unpack that archive first and choose the .iso inside it."}
    if suffix == ".7z":
        return {"ok": True, "text": "A .7z archive, %.2f GB. The build opens it and checks the disc inside." % (size / 1e9)}
    if size < 64 << 20:
        return {"ok": False, "text": "That file is %.0f MB: too small to be a game disc." % (size / 1e6)}
    return {"ok": True, "text": "%.2f GB. The build checks it is the supported edition when it reads it." % (size / 1e9)}


# ---- build ----

def start_build():
    with STATE.lock:
        if STATE.build["state"] in ("running", "stopping") or STATE.copy["state"] == "running" or STATE.send["state"] == "running":
            return
        for s in STATE.steps:
            s.update(state="waiting", progress=None, note="", seconds=None)
        STATE.build = {"state": "running", "started": time.time(), "ended": None, "message": "", "hint": ""}
        STATE.log = []
        STATE.save()
    threading.Thread(target=run_build, daemon=True).start()


def run_build():
    command = [sys.executable, "-u", str(HERE / "pipeline.py"), "--events"]
    if STATE.disc:
        command += ["--disc", STATE.disc]
    options = {"start_new_session": True} if os.name != "nt" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    p = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                         errors="replace", **options)
    with STATE.lock:
        STATE.process = p
    for line in p.stdout:
        line = line.rstrip("\r\n")
        with STATE.lock:
            if line.startswith("@@"):
                try:
                    apply_event(json.loads(line[2:]))
                except ValueError:
                    pass
            else:
                STATE.log.append(line)
                del STATE.log[:-800]
    code = p.wait()
    with STATE.lock:
        STATE.process = None
        STATE.build["ended"] = time.time()
        if STATE.build["state"] == "stopping":
            STATE.build.update(state="stopped", message="Stopped. Press Build to carry on from where it was.")
            for s in STATE.steps:
                if s["state"] == "running":
                    s["state"] = "waiting"
        elif code == 0:
            STATE.build["state"] = "done"
            STATE.find_result()
        else:
            STATE.build["state"] = "failed"
            if not STATE.build["message"]:
                STATE.build.update(message="The build stopped unexpectedly.", hint="The log has the details.")


def apply_event(e):
    s = next((s for s in STATE.steps if s["id"] == e.get("id")), None)
    if e.get("t") == "step" and s:
        s["state"] = e["state"]
        if e["state"] == "done":
            s.update(progress=1.0, seconds=e.get("seconds"))
        if e["state"] == "failed":
            STATE.build.update(message=e.get("message", ""), hint=e.get("hint", ""))
    elif e.get("t") == "progress" and s:
        s["progress"] = e.get("value")
        if "note" in e:
            s["note"] = e["note"]


def stop_build():
    with STATE.lock:
        p = STATE.process
        if not p or STATE.build["state"] != "running":
            return
        STATE.build["state"] = "stopping"
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
    else:
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


# ---- the result onto the SD card ----

def result_files():
    m = json.loads((pipeline.OUTPUT / "manifest.json").read_text())
    names = sorted(m["files"])
    nro = m["nro"]
    return [n for n in names if n != nro] + [nro], m["files"]  # the program last: a cut-short copy has none


def run_copy(dest):
    c = STATE.copy
    try:
        root = pathlib.Path(dest).expanduser()
        if not root.is_dir():
            raise RuntimeError("That folder does not exist. Put the SD card in and choose it again.")
        names, sizes = result_files()
        need = sum(sizes.values())
        have = sum((root / n).stat().st_size for n in names if (root / n).is_file() and (root / n).stat().st_size == sizes[n])
        if shutil.disk_usage(root).free < need - have:
            raise RuntimeError("The SD card does not have enough free space: %.1f GB is needed." % ((need - have) / 1e9))
        with STATE.lock:
            c.update(total=need, done=0, file="")
        for n in names:
            if c["state"] != "running":
                raise InterruptedError
            src, out = pipeline.SD / n, root / n
            with STATE.lock:
                c["file"] = n
            if out.is_file() and out.stat().st_size == sizes[n] and n != result_files()[0][-1]:
                with STATE.lock:
                    c["done"] += sizes[n]
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(out.name + ".part")
            with open(src, "rb") as r, open(tmp, "wb") as w:
                while True:
                    block = r.read(4 << 20)
                    if not block:
                        break
                    w.write(block)
                    with STATE.lock:
                        c["done"] += len(block)
                    if c["state"] != "running":
                        raise InterruptedError
            os.replace(tmp, out)
        with STATE.lock:
            c.update(state="done", file="", message=f"Copied to {root}. Eject the card safely before taking it out.")
    except InterruptedError:
        with STATE.lock:
            c.update(state="stopped", message="Stopped. Press Copy to carry on; files already there are kept.")
    except Exception as e:
        with STATE.lock:
            c.update(state="failed", message="The copy did not finish.", hint=str(e))


def start_copy(dest):
    with STATE.lock:
        if not STATE.result or STATE.build["state"] == "running" or STATE.copy["state"] == "running":
            return
        STATE.copy.update(state="running", dest=dest.strip().strip('"'), message="", hint="")
        STATE.save()
    threading.Thread(target=run_copy, args=(STATE.copy["dest"],), daemon=True).start()


class SendStop(Exception):
    def __init__(self, message, hint=""):
        super().__init__(message)
        self.message, self.hint = message, hint


def connect(host, port, user, password):
    ports = [int(port)] if str(port).strip() else list(FTP_PORTS)
    last = None
    for candidate in ports:
        try:
            ftp = ftplib.FTP()
            ftp.connect(host, candidate, timeout=8)
            ftp.login(user or "anonymous", password or "")
            ftp.sock.settimeout(120)
            return ftp, candidate
        except (OSError, EOFError, ftplib.Error) as e:
            last = e
    raise SendStop("No FTP server answered at %s (port %s)." % (host, ", ".join(map(str, ports))),
                   "Start an FTP server on the Switch (ftpd from the homebrew menu, or sys-ftpd), check the address it "
                   "shows, and keep the console and this computer on the same network. (%s)" % last)


def run_send(host, port, user, password):
    s = STATE.send
    try:
        names, sizes = result_files()
        with STATE.lock:
            s.update(total=sum(sizes.values()), sent=0, file="connecting")
        ftp, used = connect(host, port, user, password)
        with STATE.lock:
            s["port"] = str(used)
            STATE.save()
        ftp.voidcmd("TYPE I")
        made = set()
        for n in names:
            if s["state"] != "running":
                raise SendStop("Stopped. Press Send to carry on; files already there are not sent again.")
            parent = "/" + n.rsplit("/", 1)[0]
            if parent not in made:
                path = ""
                for part in parent.strip("/").split("/"):
                    path += "/" + part
                    try:
                        ftp.mkd(path)
                    except ftplib.Error:
                        pass
                made.add(parent)
            with STATE.lock:
                s["file"] = n
            try:
                there = ftp.size("/" + n)
            except (ftplib.Error, OSError):
                there = None
            if there == sizes[n] and n != names[-1]:
                with STATE.lock:
                    s["sent"] += sizes[n]
                continue

            def moved(block):
                with STATE.lock:
                    s["sent"] += len(block)
                if s["state"] != "running":
                    raise SendStop("Stopped. Press Send to carry on; files already there are not sent again.")
            with open(pipeline.SD / n, "rb") as f:
                ftp.storbinary("STOR /" + n, f, blocksize=1 << 18, callback=moved)
        try:
            ftp.quit()
        except (ftplib.Error, OSError, EOFError):
            pass
        with STATE.lock:
            s.update(state="done", file="", message=f"Everything is on the Switch in /{pipeline.SD_FOLDER}.")
    except SendStop as e:
        with STATE.lock:
            s.update(state="stopped" if e.message.startswith("Stopped") else "failed", message=e.message, hint=e.hint)
    except (OSError, EOFError, ftplib.Error) as e:
        with STATE.lock:
            s.update(state="failed", message="The transfer was interrupted.",
                     hint="Press Send again: it carries on with what is not there yet. (%s)" % e)


def start_send(host, port, user, password):
    with STATE.lock:
        if not STATE.result or STATE.send["state"] == "running" or STATE.build["state"] == "running":
            return
        STATE.send.update(state="running", host=host.strip(), port=str(port).strip(), user=user.strip(), message="", hint="")
        STATE.save()
    threading.Thread(target=run_send, args=(host.strip(), port, user.strip(), password), daemon=True).start()


def open_folder(path):
    if os.name == "nt":
        os.startfile(path)  # noqa: S606
    elif shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---- server ----

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "nx-recomp-builder"

    def log_message(self, *a):
        pass

    def local(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def reply(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.local():
            return self.reply(403, {"error": "local only"})
        url = urllib.parse.urlsplit(self.path)
        if url.path == "/api/state":
            if self.headers.get("X-Key") != KEY:
                return self.reply(403, {"error": "key"})
            STATE.last_seen = time.time()
            return self.reply(200, STATE.snapshot())
        if url.path == "/api/log":
            if urllib.parse.parse_qs(url.query).get("k", [""])[0] != KEY:
                return self.reply(403, {"error": "key"})
            try:
                body = (pipeline.WORK / "build.log").read_bytes()
            except OSError:
                body = b""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{GAME["game"]["short"]}-build.log"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        name = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        f = (UI / name).resolve()
        if UI.resolve() not in f.parents or not f.is_file():
            return self.reply(404, {"error": "not found"})
        return self.reply(200, f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))

    def do_POST(self):
        if not self.local() or self.headers.get("X-Key") != KEY:
            return self.reply(403, {"error": "key"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.reply(400, {"error": "json"})
        action = urllib.parse.urlsplit(self.path).path
        STATE.last_seen = time.time()
        if action == "/api/browse":
            kind = body.get("kind", "disc")
            if kind not in ("disc", "folder", "sd"):
                return self.reply(400, {"error": "kind"})
            STATE.busy_dialog = True
            try:
                path = browse(kind)
            finally:
                STATE.busy_dialog = False
                STATE.last_seen = time.time()
            if path:
                with STATE.lock:
                    if kind == "sd":
                        STATE.copy["dest"] = path
                    else:
                        STATE.disc, STATE.disc_note = path, look_at_disc(path)
                    STATE.save()
        elif action == "/api/disc":
            with STATE.lock:
                STATE.disc = str(body.get("path", "")).strip().strip('"')
                STATE.disc_note = look_at_disc(STATE.disc)
                STATE.save()
        elif action == "/api/build":
            start_build()
        elif action == "/api/stop":
            stop_build()
        elif action == "/api/copy":
            start_copy(str(body.get("dest", "")))
        elif action == "/api/copy-stop":
            with STATE.lock:
                if STATE.copy["state"] == "running":
                    STATE.copy["state"] = "stopping"
        elif action == "/api/send":
            start_send(str(body.get("host", "")), str(body.get("port", "")), str(body.get("user", "")),
                       str(body.get("password", "")))
        elif action == "/api/send-stop":
            with STATE.lock:
                if STATE.send["state"] == "running":
                    STATE.send["state"] = "stopping"
        elif action == "/api/open":
            if STATE.result:
                open_folder(STATE.result["folder"])
        elif action == "/api/quit":
            stop_build()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            return self.reply(404, {"error": "not found"})
        return self.reply(200, STATE.snapshot())


def watch(server):
    while True:
        time.sleep(5)
        busy = (STATE.busy_dialog or STATE.build["state"] in ("running", "stopping")
                or STATE.copy["state"] in ("running", "stopping") or STATE.send["state"] in ("running", "stopping"))
        if not busy and time.time() - STATE.last_seen > 90:
            print("\nThe page was closed, so the builder stopped. Start it again any time.", flush=True)
            server.shutdown()
            return


def main():
    global STATE
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", nargs="?", help="your disc (dragging it onto the launcher puts it here)")
    ap.add_argument("--no-window", action="store_true", help="build in this terminal; takes pipeline.py's options")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--no-browser", action="store_true", help="print the page's address instead of opening it")
    if "--no-window" in sys.argv[1:]:
        rest = [v for v in sys.argv[1:] if v != "--no-window"]
        return subprocess.call([sys.executable, "-u", str(HERE / "pipeline.py"), *rest])
    a = ap.parse_args()
    STATE = State()
    if a.disc:
        STATE.disc = str(pathlib.Path(a.disc).resolve())
    STATE.disc_note = look_at_disc(STATE.disc)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    server.daemon_threads = True
    address = "http://127.0.0.1:%d/?k=%s" % (server.server_address[1], KEY)
    print(f"{GAME['game']['name']} for Switch builder {pipeline.version()}\n")
    print("The builder's page is open in your browser. If it is not, open this address:\n\n    %s\n" % address)
    print("Keep this window open while it works. Close it (or press Ctrl+C) to stop.\n", flush=True)
    if not a.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(address)).start()
    threading.Thread(target=watch, args=(server,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    stop_build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
