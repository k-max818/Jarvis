"""The Jarvis display: a full-screen page showing what Jarvis Desktop is doing, live.

Served by Jarvis Desktop itself on 127.0.0.1 only, never on Tailscale or Wi-Fi.
Its buttons can run laptop commands, so requests from other websites are refused:
the Host must be this address, and POSTs need a header other sites cannot send.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import webbrowser
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import psutil

import accounts
import chat_models as models
import window_control
from memory import Memory, about_me

PORT = 8010
TITLE = "Jarvis display"  # also how Jarvis Desktop recognises this window
EDGE = Path(os.environ.get("ProgramFiles(x86)", "")) / r"Microsoft\Edge\Application\msedge.exe"
PAGE = Path(__file__).with_name("hud.html")
ORB_TITLE = TITLE + " orb "  # plus a number, one per extra monitor
MAX_BODY = 10_000
user32 = ctypes.WinDLL("user32")
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.FindWindowW.restype = user32.MonitorFromWindow.restype = ctypes.c_void_p


def extra_monitors() -> list[tuple[int, int, int, int]]:
    """(left, top, right, bottom) in real pixels of every monitor except the main one."""
    found: list[tuple[int, int, int, int]] = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.RECT), ctypes.c_ssize_t)
    def add(_monitor, _dc, r, _data):
        found.append((r.contents.left, r.contents.top, r.contents.right, r.contents.bottom))
        return 1

    before = user32.SetThreadDpiAwarenessContext(-4)  # per monitor, so scaling doesn't change the numbers
    try:
        user32.EnumDisplayMonitors(None, None, add, 0)
    finally:
        user32.SetThreadDpiAwarenessContext(before)
    return sorted(r for r in found if r[:2] != (0, 0))  # Windows puts the main monitor at 0, 0


class Hud:
    def __init__(self, agent, port: int = PORT) -> None:
        self.agent = agent
        self.port = port
        self.monitors: list[tuple[int, int, int, int]] = []  # the ones showing an orb
        self.orb_lock = threading.Lock()
        self.slow: dict = {"system": {}, "links": [], "know": {}}

    # -- data --------------------------------------------------------------
    def refresh(self) -> None:
        """The parts that take time to read; refreshed every few seconds in the background."""
        def up(client: httpx.Client, path: str) -> bool:
            try:
                return client.get(path, timeout=3).status_code == 200
            except httpx.HTTPError:
                return False

        a = self.agent
        saved = accounts.load()
        battery = psutil.sensors_battery()
        known = Memory()  # its own copy: reloading the agent's could drop an answer being saved
        enrolled = a.voiceprint.enrolled
        self.slow = {
            "system": {
                "Processor": round(psutil.cpu_percent()),
                "Memory": round(psutil.virtual_memory().percent),
                "Disk": round(psutil.disk_usage(str(Path.home().anchor)).percent),
                **({"Battery": round(battery.percent)} if battery else {}),
            },
            "links": [
                {"name": "Jarvis server", "ok": up(a.http, "/health"), "yes": "Online", "no": "Offline"},
                {"name": "Ollama", "ok": up(a.ollama, "/api/version"), "yes": "Online", "no": "Offline"},
                {"name": "Voice lock", "ok": enrolled, "yes": "Only you", "no": "Answers anyone"},
                {"name": "Gmail", "ok": "gmail" in saved, "yes": "Connected", "no": "Not set up"},
                {"name": "Phone calls", "ok": "twilio" in saved, "yes": "Connected", "no": "Not set up"},
            ],
            "know": {
                "name": known.profile.get("name", ""),
                "notes": len(known.facts),
                "about": len(about_me()),
                "voice": enrolled,
                "gmail": "gmail" in saved,
            },
        }

    def keep_fresh(self) -> None:
        while not self.agent.stopping.is_set():
            try:
                self.refresh()
                if extra_monitors() != self.monitors:  # one was plugged in or unplugged
                    self.show_orbs()
            except Exception as e:  # a half-written file must not end the updates
                print(f"  display update failed: {e!r}", flush=True)
            time.sleep(4)

    def state(self) -> dict:
        a, now = self.agent, models.current()
        return {
            **self.slow,
            "state": a.state,
            "detail": a.detail,
            "level": round(a.level(), 3),
            "muted": a.muted.is_set(),
            "turns": list(a.turns),
            "models": [
                {"key": m.key, "label": m.label, "about": m.about, "ready": models.ready(m), "on": m is now}
                for m in models.MODELS
            ],
        }

    def do(self, body: dict) -> str:
        """Carry out one button press; returns a message to show, if any."""
        a, act = self.agent, body.get("act")
        if act == "say":
            if text := str(body.get("text", "")).strip()[:2000]:
                a.typed.put(text)
        elif act == "talk":
            a.talk_now.set()
        elif act == "stop":
            a.stop_speaking()
        elif act == "mute":
            a.set_muted(not a.muted.is_set())
        elif act == "model":
            if m := next((m for m in models.MODELS if m.key == body.get("key")), None):
                return models.switch(m)
        return ""

    # -- web server ----------------------------------------------------------
    def start(self) -> bool:
        hud, hosts = self, {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def reply(self, code: int, body: bytes, kind: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", f"{kind}; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.headers.get("Host") not in hosts:
                    return self.reply(403, b"{}")
                if self.path in ("/", "/orb"):
                    return self.reply(200, PAGE.read_bytes(), "text/html")
                if self.path == "/state":
                    return self.reply(200, json.dumps(hud.state()).encode())
                self.reply(404, b"{}")

            def do_POST(self):
                size = self.headers.get("Content-Length", "")
                if not size.isdigit() or int(size) > MAX_BODY:
                    self.close_connection = True  # its body is never read
                    return self.reply(400, b"{}")
                raw = self.rfile.read(int(size))
                if self.headers.get("Host") not in hosts or self.headers.get("X-Jarvis") != "1":
                    return self.reply(403, b"{}")
                if self.path != "/do":
                    return self.reply(404, b"{}")
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    return self.reply(400, b"{}")
                self.reply(200, json.dumps({"message": hud.do(body)}).encode())

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = False  # on Windows, reuse would let two programs share the port

        try:
            self.server = Server(("127.0.0.1", self.port), Handler)
        except OSError as e:
            print(f"  the display is off: port {self.port} is in use ({e})", flush=True)
            return False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        threading.Thread(target=self.keep_fresh, daemon=True).start()
        return True

    # -- the orb on every other monitor ----------------------------------------
    def close_orbs(self) -> None:
        """Windows moves the windows of an unplugged monitor onto the ones left, so close them."""
        for n in range(1, 10):
            if hwnd := user32.FindWindowW(None, f"{ORB_TITLE}{n}"):
                user32.PostMessageW(ctypes.c_void_p(hwnd), 0x10, 0, 0)  # WM_CLOSE

    def show_orbs(self) -> None:
        """One full-screen orb per extra monitor, above other windows but without taking the keyboard."""
        with self.orb_lock:
            monitors = extra_monitors()
            if monitors != self.monitors:
                self.close_orbs()
                time.sleep(0.5)
                self.monitors = monitors
            for n, rect in enumerate(monitors, 1):
                try:
                    self.show_orb(n, rect)
                except LookupError as e:  # Windows can refuse to bring it forward
                    print(f"  {e}", flush=True)

    def show_orb(self, n: int, rect: tuple[int, int, int, int]) -> None:
        title, front = f"{ORB_TITLE}{n}", window_control.foreground_window()
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            if not EDGE.is_file():
                return
            subprocess.Popen([str(EDGE), f"--app=http://127.0.0.1:{self.port}/orb#{n}"])
            for _ in range(100):
                time.sleep(0.1)
                if hwnd := user32.FindWindowW(None, title):
                    break
            else:
                print(f"  the orb for monitor {n + 1} did not open", flush=True)
                return
        h, (left, top, right, bottom) = ctypes.c_void_p(hwnd), rect
        before = user32.SetThreadDpiAwarenessContext(-4)
        try:
            size = wintypes.RECT()

            def fills(seconds: float) -> bool:
                end = time.monotonic() + seconds
                while True:
                    user32.GetWindowRect(h, ctypes.byref(size))
                    now = (size.left, size.top, size.right, size.bottom)
                    if all(abs(a - b) <= 2 for a, b in zip(now, rect)):  # Edge restores 1 pixel short
                        return True
                    if time.monotonic() > end:
                        return False
                    time.sleep(0.1)

            if user32.IsIconic(h):
                user32.ShowWindow(h, 9)  # restore
            if not fills(1):
                user32.ShowWindow(h, 4)  # out of maximized, so it can move
                # Inside the monitor first: Edge goes full screen on the monitor it is on.
                user32.SetWindowPos(h, None, left + 50, top + 50, (right - left) // 2, (bottom - top) // 2, 0x14)
                time.sleep(0.3)
                for _ in range(2):  # Edge ignores the key while it is still loading
                    window_control.bring_to_front(hwnd)
                    window_control._send([(0x7A, 0, 0), (0x7A, 0, window_control._KEYUP)])  # F11
                    if fills(4):
                        break
                else:
                    print(f"  the orb for monitor {n + 1} would not go full screen", flush=True)
            if front and window_control.foreground_window() == hwnd:
                user32.SetForegroundWindow(ctypes.c_void_p(front))  # keep typing where the user was
            for layer in (-1, -2):  # to the top, then not pinned there
                user32.SetWindowPos(h, ctypes.c_void_p(layer), 0, 0, 0, 0, 0x13)
        finally:
            user32.SetThreadDpiAwarenessContext(before)

    def open(self) -> None:
        self.open_display()
        self.show_orbs()

    def open_display(self) -> None:
        """Open as its own app window in Edge, or in the default browser without Edge."""
        # A window left from before a restart reconnects by itself, so reuse it.
        if hwnd := ctypes.windll.user32.FindWindowW(None, TITLE):
            if ctypes.windll.user32.IsIconic(ctypes.c_void_p(hwnd)):
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), 9)  # restore
            try:
                window_control.bring_to_front(hwnd)
            except LookupError as e:  # Windows can refuse; Jarvis still listens
                print(f"  {e}", flush=True)
            return
        url = f"http://127.0.0.1:{self.port}/"
        if EDGE.is_file():
            subprocess.Popen([str(EDGE), f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open(url)
