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
PAGE = Path(__file__).with_name("hud.html")
MAX_BODY = 10_000


class Hud:
    def __init__(self, agent, port: int = PORT) -> None:
        self.agent = agent
        self.port = port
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
                if self.path == "/":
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

    def open(self) -> None:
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
        edge = Path(os.environ.get("ProgramFiles(x86)", "")) / r"Microsoft\Edge\Application\msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), f"--app={url}", "--start-maximized"])
        else:
            webbrowser.open(url)
