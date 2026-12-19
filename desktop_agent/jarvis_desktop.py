"""Jarvis Desktop: say "Hey Jarvis", ask a question, hear the answer.

Runs on the laptop next to the Jarvis server (deploy/windows/jarvis-phone-server.ps1)
and uses its API for speech-to-text, chat and Kokoro voice. The microphone is only
checked for the wake word until it hears "Hey Jarvis"; nothing is recorded or sent
before that.

    .venv\\Scripts\\python.exe desktop_agent\\jarvis_desktop.py
    .venv\\Scripts\\python.exe desktop_agent\\jarvis_desktop.py --no-tray --threshold 0.6
"""

from __future__ import annotations

import argparse
import io
import re
import threading
import time
from pathlib import Path
from typing import Callable

import httpx
import numpy as np
import sounddevice as sd
import soundfile as sf

from openjarvis.speech.voice_io import record_until_silence

SAMPLE_RATE = 16000
CHUNK = 1280  # 80 ms, the frame size openWakeWord expects
WAKE_MODEL = "hey_jarvis"
HISTORY_TURNS = 10
HISTORY_IDLE_RESET_S = 5 * 60
KEY_FILE = Path.home() / ".openjarvis" / "api-key.txt"
SYSTEM_PROMPT = (
    "You are Jarvis, a calm, helpful voice assistant on the user's laptop. "
    "Your reply is spoken aloud, so answer in one to three short sentences, "
    "with no lists, markdown or emoji."
)

States = ("idle", "listening", "thinking", "speaking", "muted", "error")


def tone(freqs: list[float], dur: float = 0.09, volume: float = 0.18) -> None:
    """Short soft chime, played and waited on."""
    t = np.linspace(0, dur, int(24000 * dur), endpoint=False)
    fade = np.minimum(1, np.minimum(t, dur - t) / 0.015)
    wave = np.concatenate([np.sin(2 * np.pi * f * t) * fade for f in freqs]) * volume
    sd.play(wave.astype(np.float32), 24000)
    sd.wait()


def for_speech(text: str) -> str:
    """Markdown symbols read badly out loud."""
    text = re.sub(r"```.*?```", " code block ", text, flags=re.S)
    return re.sub(r"[*_#`>|]", "", text).strip()


class JarvisDesktop:
    def __init__(
        self,
        server: str,
        api_key: str,
        model: str,
        voice: str,
        threshold: float,
        on_state: Callable[[str, str], None] = lambda s, d: None,
    ) -> None:
        from openwakeword.model import Model

        self.wake = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        self.http = httpx.Client(
            base_url=server.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(300, connect=5),
        )
        self.model = model
        self.voice = voice
        self.threshold = threshold
        self.on_state = on_state
        self.muted = threading.Event()
        self.stopping = threading.Event()
        self.history: list[dict] = []
        self.last_turn = 0.0

    # -- state -------------------------------------------------------------
    def set_state(self, state: str, detail: str = "") -> None:
        print(f"[{state}] {detail}".rstrip(), flush=True)
        self.on_state(state, detail)

    def set_muted(self, muted: bool) -> None:
        (self.muted.set if muted else self.muted.clear)()
        sd.stop()  # also cuts Jarvis off mid-sentence
        self.set_state("muted" if muted else "idle")

    # -- server calls ------------------------------------------------------
    def transcribe(self, wav: bytes) -> str:
        r = self.http.post(
            "/v1/speech/transcribe", files={"file": ("speech.wav", wav, "audio/wav")}
        )
        r.raise_for_status()
        return (r.json().get("text") or "").strip()

    def chat(self, text: str) -> str:
        if time.time() - self.last_turn > HISTORY_IDLE_RESET_S:
            self.history = []
        self.history.append({"role": "user", "content": text})
        self.history = self.history[-HISTORY_TURNS * 2 :]
        r = self.http.post(
            "/v1/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *self.history],
                "stream": False,
                "max_tokens": 300,
            },
        )
        r.raise_for_status()
        reply = r.json()["choices"][0]["message"]["content"] or ""
        self.history.append({"role": "assistant", "content": reply})
        self.last_turn = time.time()
        return reply

    def speak(self, text: str) -> None:
        r = self.http.post(
            "/v1/speech/synthesize", json={"text": for_speech(text), "voice_id": self.voice}
        )
        r.raise_for_status()
        data, sr = sf.read(io.BytesIO(r.content), dtype="float32")
        sd.play(data, sr)
        sd.wait()

    # -- main loop ---------------------------------------------------------
    def wait_for_wake_word(self) -> bool:
        """Block until the wake word is heard. False if muted or stopping."""
        self.wake.reset()
        with sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=CHUNK
        ) as stream:
            while not (self.stopping.is_set() or self.muted.is_set()):
                chunk, _ = stream.read(CHUNK)
                score = self.wake.predict(chunk[:, 0])[WAKE_MODEL]
                if score >= self.threshold:
                    return True
        return False

    def handle_request(self) -> None:
        self.set_state("listening", "go ahead")
        tone([660, 880])
        wav = record_until_silence()
        if self.muted.is_set():
            return
        self.set_state("thinking", "transcribing")
        text = self.transcribe(wav)
        if not text:
            self.set_state("idle", "heard nothing")
            return
        self.set_state("thinking", f"you: {text}")
        reply = self.chat(text)
        if self.muted.is_set():
            return
        self.set_state("speaking", f"jarvis: {reply}")
        self.speak(reply)

    def run(self) -> None:
        self.set_state("idle", 'say "Hey Jarvis"')
        while not self.stopping.is_set():
            if self.muted.is_set():
                time.sleep(0.2)
                continue
            try:
                if not self.wait_for_wake_word():
                    continue
                self.handle_request()
            except httpx.ConnectError:
                self.set_state("error", "I can't reach the Jarvis server. Is it running?")
                tone([330, 247])
                time.sleep(2)
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                msg = "The API key was rejected." if code == 401 else f"Server problem ({code})."
                self.set_state("error", msg)
                tone([330, 247])
            except sd.PortAudioError as e:
                self.set_state("error", f"Microphone problem: {e}")
                time.sleep(3)
            if not self.muted.is_set():
                self.set_state("idle", 'say "Hey Jarvis"')


# -- tray icon ---------------------------------------------------------------
COLORS = {
    "idle": (142, 142, 147),
    "listening": (10, 132, 255),
    "thinking": (94, 92, 230),
    "speaking": (191, 90, 242),
    "muted": (72, 72, 74),
    "error": (255, 69, 58),
}


def icon_image(state: str):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((8, 8, 56, 56), fill=COLORS.get(state, COLORS["idle"]))
    return img


def run_with_tray(agent: JarvisDesktop) -> None:
    import pystray

    def on_state(state: str, detail: str) -> None:
        icon.icon = icon_image(state)
        icon.title = f"Jarvis: {state}" + (f" - {detail}"[:100] if detail else "")

    def quit_(icon_, _item) -> None:
        agent.stopping.set()
        sd.stop()
        icon_.stop()

    icon = pystray.Icon(
        "jarvis",
        icon_image("idle"),
        "Jarvis",
        menu=pystray.Menu(
            pystray.MenuItem(
                "Mute",
                lambda _i, _m: agent.set_muted(not agent.muted.is_set()),
                checked=lambda _m: agent.muted.is_set(),
            ),
            pystray.MenuItem("Quit", quit_),
        ),
    )
    agent.on_state = on_state
    threading.Thread(target=agent.run, daemon=True).start()
    icon.run()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="qwen3.5:2b")
    ap.add_argument("--voice", default="bm_george", help="Kokoro voice ID")
    ap.add_argument(
        "--threshold", type=float, default=0.5, help="wake sensitivity, 0-1; higher = fewer false wakes"
    )
    ap.add_argument("--no-tray", action="store_true", help="run in the console only")
    args = ap.parse_args()

    if not KEY_FILE.exists():
        raise SystemExit(f"No API key at {KEY_FILE}. Start the Jarvis server script once first.")
    agent = JarvisDesktop(
        args.server, KEY_FILE.read_text().strip(), args.model, args.voice, args.threshold
    )
    if args.no_tray:
        try:
            agent.run()
        except KeyboardInterrupt:
            agent.stopping.set()
    else:
        run_with_tray(agent)


if __name__ == "__main__":
    main()
