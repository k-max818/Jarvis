"""Jarvis Desktop: say "Hey Jarvis", ask a question, hear the answer.

Runs on the laptop next to the Jarvis server (deploy/windows/jarvis-phone-server.ps1)
and uses its API for speech-to-text, chat and Kokoro voice. Questions about the
screen ("what's on my screen?", "what does this error mean?") take a screenshot in
memory and send it, with the question, to the local Ollama vision model; the image
is never written to disk or sent anywhere else. The microphone is only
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
from collections import deque
from pathlib import Path
from typing import Callable

import httpx
import numpy as np
import sounddevice as sd
import soundfile as sf

import actions
import memory as mem
import chat_models as models
import voiceprint
import window_control
from brain import (  # noqa: F401  (re-exported for selftest)
    SCREEN_WIDTH,
    Brain,
    capture_screen_jpeg_b64,
    wants_screen,
)
from openjarvis.speech.voice_io import record_until_silence

SAMPLE_RATE = 16000
CHUNK = 1280  # 80 ms, the frame size openWakeWord expects
WAKE_MODEL = "hey_jarvis"
WAKE_AUDIO_CHUNKS = 19  # last ~1.5 s: "Hey Jarvis" itself
KEY_FILE = Path.home() / ".openjarvis" / "api-key.txt"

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


class JarvisDesktop(Brain):
    """Brain plus the voice loop: wake word, microphone, speaker and tray."""

    def __init__(
        self,
        server: str,
        api_key: str,
        model: str,
        voice: str,
        threshold: float,
        voice_threshold: float = voiceprint.DEFAULT_THRESHOLD,
        voice_check: bool = True,
        ollama_url: str = "http://127.0.0.1:11434",
        screen_width: int = SCREEN_WIDTH,
        on_state: Callable[[str, str], None] = lambda s, d: None,
    ) -> None:
        from openwakeword.model import Model

        super().__init__(server, api_key, model, ollama_url, screen_width)
        self.wake = Model(wakeword_models=[WAKE_MODEL], inference_framework="onnx")
        self.voice = voice
        self.threshold = threshold
        self.on_state = on_state
        self.muted = threading.Event()
        self.stopping = threading.Event()
        self.voiceprint = voiceprint.Voiceprint(threshold=voice_threshold)
        self.voice_check = voice_check
        self.wake_audio = np.zeros(0, dtype=np.float32)  # "Hey Jarvis" itself, for the voice check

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

    def onboard(self) -> str:
        self.get_to_know(only_missing=False)
        return ""

    def answer_about_screen(self, question: str, history: list[dict] | None = None) -> str:
        """Screenshot now, then say a quick acknowledgement while the model reads it."""
        image = capture_screen_jpeg_b64(self.screen_width)
        result: dict = {}

        def work() -> None:
            try:
                result["reply"] = self.look(question, image, history)
            except Exception as e:  # re-raised on the caller's thread
                result["error"] = e

        t = threading.Thread(target=work, daemon=True)
        t.start()
        self.set_state("speaking", "let me take a look")
        self.speak("Let me take a look.")
        self.set_state("thinking", "reading your screen")
        t.join()
        if "error" in result:
            raise result["error"]
        return result["reply"]

    def speak(self, text: str) -> None:
        r = self.http.post(
            "/v1/speech/synthesize", json={"text": for_speech(text), "voice_id": self.voice}
        )
        r.raise_for_status()
        data, sr = sf.read(io.BytesIO(r.content), dtype="float32")
        sd.play(data, sr)
        sd.wait()

    # -- getting to know the user -------------------------------------------
    def ask(self, question: str) -> str:
        """Speak a question and return the transcribed spoken answer."""
        self.set_state("speaking", question)
        self.speak(question)
        self.set_state("listening", "your answer")
        tone([660, 880])
        answer = self.transcribe(record_until_silence(max_seconds=30))
        print(f"  you: {answer}", flush=True)
        return answer

    def get_to_know(self, only_missing: bool) -> None:
        """Ask the get-to-know-you questions; answers are saved one by one as they come."""
        self.speak(
            "Before we carry on, I'd like to get to know you a little. "
            "Say skip to pass on a question, or stop to finish another time."
        )
        for key, question in mem.QUESTIONS:
            if self.stopping.is_set() or self.muted.is_set():
                return
            if only_missing and self.memory.profile.get(key):
                continue
            answer = self.ask(question)
            said = actions.normalize(answer)
            if said in ("stop", "stop asking", "that's enough", "finish", "later", "not now"):
                break
            if not said or said in ("skip", "pass", "next", "skip it", "next question"):
                continue
            self.memory.set_answer(key, answer)
        self.memory.finish_onboarding()
        self.speak(f"Thank you, {self.memory.address}. I'll keep all of that in mind.")

    # -- main loop ---------------------------------------------------------
    def wait_for_wake_word(self) -> bool:
        """Block until the wake word is heard. False if muted or stopping."""
        self.wake.reset()
        recent: deque = deque(maxlen=WAKE_AUDIO_CHUNKS)
        with sd.InputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=CHUNK
        ) as stream:
            while not (self.stopping.is_set() or self.muted.is_set()):
                chunk, _ = stream.read(CHUNK)
                recent.append(chunk[:, 0])
                score = self.wake.predict(chunk[:, 0])[WAKE_MODEL]
                if score >= self.threshold:
                    self.wake_audio = np.concatenate(recent).astype(np.float32) / 32768
                    # Before the chime or anything else can take focus: this is the window to control.
                    self.target_window = window_control.foreground_window()
                    return True
        return False

    def handle_request(self) -> None:
        self.set_state("listening", "go ahead")
        tone([660, 880])
        wav = record_until_silence()
        if self.muted.is_set() or not self.is_my_voice(wav):
            return
        self.set_state("thinking", "transcribing")
        text = self.transcribe(wav)
        if not text:
            self.set_state("idle", "heard nothing")
            return
        self.set_state("thinking", f"you: {text}")
        reply = self.respond(text)
        if self.muted.is_set() or not reply:
            return
        self.set_state("speaking", f"jarvis: {reply}")
        self.speak(reply)

    # -- voice recognition ---------------------------------------------------
    def is_my_voice(self, wav: bytes) -> bool:
        """Check "Hey Jarvis" plus the request against the voiceprint; everyone passes until one is saved."""
        if not (self.voice_check and self.voiceprint.enrolled):
            return True
        try:
            ok, score = self.voiceprint.matches(np.concatenate([self.wake_audio, voiceprint.wav_to_pcm(wav)]))
        except Exception as e:  # a missing or broken model must not lock the user out
            self.set_state("error", f"voice check failed, answering anyway: {e}")
            return True
        print(f"  voice match {score:.2f} (needs {self.voiceprint.threshold:.2f})", flush=True)
        if not ok:
            self.set_state("idle", f"not your voice ({score:.2f})")
            tone([247])
        return ok

    def learn_voice(self) -> str:
        """Record the enrollment sentences. Reaching here already passed the voice check,
        so only the current user can replace or remove their voiceprint."""
        self.speak("I'll learn your voice. After each chime, read back the sentence I say.")
        clips = []
        for sentence in voiceprint.ENROLL_SENTENCES:
            if self.stopping.is_set() or self.muted.is_set():
                return ""
            self.set_state("speaking", sentence)
            self.speak(f"Please say: {sentence}")
            self.set_state("listening", "repeat the sentence")
            tone([660, 880])
            pcm = voiceprint.wav_to_pcm(record_until_silence(max_seconds=15))
            if len(pcm) >= 1.5 * voiceprint.SAMPLE_RATE:
                clips.append(pcm)
        if len(clips) < 3:
            return "I didn't hear enough to learn your voice. Let's try again later."
        self.voiceprint.enroll(clips)
        return f"Got it, {self.memory.address}. From now on I'll only answer your voice."

    def forget_voice(self) -> str:
        self.voiceprint.path.unlink(missing_ok=True)
        self.voiceprint.vector = None
        return "Done. I've forgotten your voice, so I'll answer anyone again."

    def run(self) -> None:
        if self.memory.needs_onboarding:
            try:
                self.get_to_know(only_missing=True)
            except (httpx.HTTPError, sd.PortAudioError) as e:
                self.set_state("error", f"Skipping the questions for now: {e}")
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

    def model_item(m: models.Model):
        return pystray.MenuItem(
            m.label[0].upper() + m.label[1:],
            lambda _i, _m: print(f"[model] {models.switch(m)}", flush=True),
            checked=lambda _m: models.current() is m,
            radio=True,
            enabled=lambda _m: models.ready(m),  # gray until its key is in cloud-keys.env
        )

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
            pystray.MenuItem("Model", pystray.Menu(*[model_item(m) for m in models.MODELS])),
            pystray.MenuItem("Quit", quit_),
        ),
    )
    agent.on_state = on_state
    threading.Thread(target=agent.run, daemon=True).start()
    icon.run()


def mic_sends_audio(device: int, seconds: float = 1.0) -> bool:
    """True if the device delivers any frames (a dead USB mic delivers none)."""
    frames = [0]

    def cb(_data, n, _t, _s) -> None:
        frames[0] += n

    try:
        with sd.InputStream(device=device, samplerate=SAMPLE_RATE, channels=1, dtype="int16", callback=cb):
            time.sleep(seconds)
    except sd.PortAudioError:
        return False
    return frames[0] > 0


def pick_mic(spec: str | None) -> str:
    """Point sounddevice's default input at a working mic; return its name.

    spec: a device index or part of its name. Without one, keep the Windows
    default mic unless it is silent, then use the first mic that sends audio.
    """
    default_in = sd.default.device[0]
    if default_in is None or default_in < 0:
        default_in = sd.query_devices(kind="input")["index"]
    api = sd.query_devices(default_in)["hostapi"]  # stay on the default's host API (MME)
    mics = [d["index"] for d in sd.query_devices() if d["max_input_channels"] > 0 and d["hostapi"] == api]
    if spec:
        found = [i for i in mics if spec == str(i) or spec.lower() in sd.query_devices(i)["name"].lower()]
        if not found:
            names = ", ".join(f"{i}: {sd.query_devices(i)['name']}" for i in mics)
            raise SystemExit(f"No microphone matches {spec!r}. Mics: {names}")
        chosen = found[0]
    else:
        candidates = [default_in] + [i for i in mics if i != default_in]
        chosen = next((i for i in candidates if mic_sends_audio(i)), default_in)
    sd.default.device = (chosen, sd.default.device[1])
    return sd.query_devices(chosen)["name"]


def already_running() -> bool:
    """True if another Jarvis Desktop holds the lock (two copies talk over each other)."""
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    # Kept for the life of the process; Windows releases it when this copy exits.
    main.mutex = kernel32.CreateMutexW(None, False, "Local\\JarvisDesktopSingleInstance")
    return kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def main() -> None:
    if already_running():
        raise SystemExit("Jarvis Desktop is already running (check the tray icon). Quit it before starting another.")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="qwen3-vl:4b-instruct")
    ap.add_argument("--voice", default="bm_george", help="Kokoro voice ID")
    ap.add_argument(
        "--threshold", type=float, default=0.5, help="wake sensitivity, 0-1; higher = fewer false wakes"
    )
    ap.add_argument(
        "--screen-width", type=int, default=SCREEN_WIDTH, help="screenshot width for screen questions"
    )
    ap.add_argument("--no-tray", action="store_true", help="run in the console only")
    ap.add_argument("--mic", help="microphone index or part of its name (default: first working mic)")
    ap.add_argument("--voice-threshold", type=float, default=voiceprint.DEFAULT_THRESHOLD,
                    help="how closely a voice must match the saved voiceprint, 0-1; higher = stricter")
    ap.add_argument("--no-voice-check", action="store_true", help="answer anyone, even with a voiceprint saved")
    args = ap.parse_args()

    if not KEY_FILE.exists():
        raise SystemExit(f"No API key at {KEY_FILE}. Start the Jarvis server script once first.")
    print(f"mic: {pick_mic(args.mic)}", flush=True)
    agent = JarvisDesktop(
        args.server,
        KEY_FILE.read_text().strip(),
        args.model,
        args.voice,
        args.threshold,
        voice_threshold=args.voice_threshold,
        voice_check=not args.no_voice_check,
        screen_width=args.screen_width,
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
