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
import queue
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

import httpx
import numpy as np
import sounddevice as sd
import soundfile as sf

import actions
import memory as mem
import chat_models as models
import hud
import voiceprint
import window_control
from brain import (  # noqa: F401  (re-exported for selftest)
    SCREEN_WIDTH,
    Brain,
    capture_screen_jpeg_b64,
    wants_screen,
)
from openjarvis.core.utils import run_at_full_speed
from openjarvis.speech.voice_io import record_until_silence

SAMPLE_RATE = 16000
CHUNK = 1280  # 80 ms, the frame size openWakeWord expects
WAKE_MODEL = "hey_jarvis"
WAKE_AUDIO_CHUNKS = 19  # last ~1.5 s: "Hey Jarvis" itself
CHIME_SECONDS = 0.6  # the chime plays over the start of the recording; it is not speech
# Words Whisper should expect; without them it mishears "Jarvis" and laptop terms.
HOTWORDS = "Jarvis, laptop, memory, RAM, CPU, battery, percent, email, Claude, Nemotron"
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


def without_wake_phrase(text: str) -> str:
    """Drop the leading "Hey Jarvis", however it was heard ("Hey Travis")."""
    return re.sub(r"^\W*(?:(?:hey|hi|hay)\W+\w+|jarvis)\b\W*", "", text, flags=re.I)


def sentences(text: str) -> list[str]:
    """Split a reply for speaking; very short sentences join the next so the voice stays natural."""
    out: list[str] = []
    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])|\n+", text):
        if out and len(out[-1]) < 20:
            out[-1] += " " + s
        elif s.strip():
            out.append(s)
    return out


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
        self.state, self.detail = "thinking", "starting"
        self.turns: deque = deque(maxlen=20)  # what was said this session, for the display
        self.typed: queue.Queue[str] = queue.Queue()  # requests typed in the display
        self.hush = threading.Event()  # drop the rest of what is being said
        self.talk_now = threading.Event()  # the display's sphere: listen without the wake word
        self.on_wake = lambda: None  # brings the display forward
        self.last_window = 0  # the last window in front that was not the display
        self._mic = (0.0, 0.0)  # (when, loudness 0-1)
        self._voice: tuple[float, np.ndarray] | None = None  # (start, loudness per 50 ms) while speaking
        self.mic = None  # the open microphone, handed from the wake word to the recording
        self.wake_audio = np.zeros(0, dtype=np.float32)  # "Hey Jarvis" itself, for the voice check

    # -- state -------------------------------------------------------------
    def set_state(self, state: str, detail: str = "") -> None:
        self.state, self.detail = state, detail
        print(f"[{state}] {detail}".rstrip(), flush=True)
        self.on_state(state, detail)

    def set_muted(self, muted: bool) -> None:
        (self.muted.set if muted else self.muted.clear)()
        self.hush.set()
        sd.stop()  # also cuts Jarvis off mid-sentence
        self.set_state("muted" if muted else "idle")

    # -- the display ---------------------------------------------------------
    def level(self) -> float:
        """How loud Jarvis or the microphone is right now, 0-1."""
        now = time.monotonic()
        if voice := self._voice:
            i = int((now - voice[0]) / 0.05)
            return float(voice[1][i]) if i < len(voice[1]) else 0.0
        return self._mic[1] if now - self._mic[0] < 0.4 else 0.0

    def hear_level(self, rms: float) -> None:
        self._mic = (time.monotonic(), min(1.0, rms / 4000))

    def record(self, **kw) -> bytes:
        return record_until_silence(on_level=self.hear_level, **kw)

    def stop_speaking(self) -> None:
        if self.state == "speaking":
            self.hush.set()
            sd.stop()

    def note_window(self) -> None:
        hwnd = window_control.foreground_window()
        if hwnd and not window_control.window_title(hwnd).startswith(hud.TITLE):
            self.last_window = hwnd

    def capture_screen(self) -> str:
        """Screenshot with the display out of the way, even if it only shows behind other windows."""
        import ctypes

        user32 = ctypes.windll.user32
        front = window_control.foreground_window()
        hwnd = user32.FindWindowW(None, hud.TITLE)
        shown = bool(hwnd) and not user32.IsIconic(ctypes.c_void_p(hwnd))
        if shown:
            user32.ShowWindow(ctypes.c_void_p(hwnd), 6)  # minimize
            time.sleep(0.5)  # wait for the animation
        try:
            return capture_screen_jpeg_b64(self.screen_width)
        finally:
            if shown:
                # 9 restores and brings forward; 4 restores without taking focus from the user.
                user32.ShowWindow(ctypes.c_void_p(hwnd), 9 if hwnd == front else 4)

    # -- server calls ------------------------------------------------------
    def transcribe(self, wav: bytes) -> str:
        r = self.http.post(
            "/v1/speech/transcribe",
            files={"file": ("speech.wav", wav, "audio/wav")},
            data={"language": "en", "hotwords": HOTWORDS},
        )
        r.raise_for_status()
        return (r.json().get("text") or "").strip()

    def onboard(self) -> str:
        self.get_to_know(only_missing=False)
        return ""

    def answer_about_screen(self, question: str, history: list[dict] | None = None) -> str:
        """Screenshot now, then say a quick acknowledgement while the model reads it."""
        image = self.capture_screen()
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

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        for _ in range(2):  # Smart App Control can block a voice file once, then allow it
            r = self.http.post("/v1/speech/synthesize", json={"text": text, "voice_id": self.voice})
            if r.status_code < 500:
                break
        r.raise_for_status()
        return sf.read(io.BytesIO(r.content), dtype="float32")

    def speak(self, text: str) -> None:
        """Say it sentence by sentence, making the next one while the current one plays."""
        self.hush.clear()
        maker = ThreadPoolExecutor(1)
        clips = [maker.submit(self.synthesize, s) for s in sentences(for_speech(text))]
        try:
            for clip in clips:
                if self.hush.is_set():
                    return
                data, sr = clip.result()
                if not self.hush.is_set():
                    self.play(data, sr)
        finally:
            maker.shutdown(wait=False, cancel_futures=True)

    def play(self, data: np.ndarray, sr: int) -> None:
        step = max(1, sr // 20)
        mono = data if data.ndim == 1 else data.mean(axis=1)
        loud = np.array([np.sqrt(np.mean(mono[i : i + step] ** 2)) for i in range(0, len(mono), step)])
        self._voice = (time.monotonic(), np.minimum(1, loud * 5))
        try:
            sd.play(data, sr)
            sd.wait()
        finally:
            self._voice = None

    # -- getting to know the user -------------------------------------------
    def ask(self, question: str) -> str:
        """Speak a question and return the transcribed spoken answer."""
        self.set_state("speaking", question)
        self.speak(question)
        self.set_state("listening", "your answer")
        tone([660, 880])
        answer = self.transcribe(self.record(max_seconds=30))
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
        """Block until the wake word or the display's talk button. False if muted, stopping or typed to.

        On True the microphone stays open in self.mic, so words said right after
        "Hey Jarvis" are not lost.
        """
        self.wake.reset()
        recent: deque = deque(maxlen=WAKE_AUDIO_CHUNKS)
        stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=CHUNK)
        try:
            stream.start()
            while not (self.stopping.is_set() or self.muted.is_set() or not self.typed.empty()):
                chunk, _ = stream.read(CHUNK)
                self.hear_level(float(np.sqrt(np.mean(chunk.astype(np.float32) ** 2))))
                self.note_window()
                if self.talk_now.is_set():
                    self.talk_now.clear()
                    self.wake_audio = np.zeros(0, dtype=np.float32)
                    self.target_window = self.last_window
                    self.mic = stream
                    return True
                recent.append(chunk[:, 0])
                score = self.wake.predict(chunk[:, 0])[WAKE_MODEL]
                if score >= self.threshold:
                    self.wake_audio = np.concatenate(recent).astype(np.float32) / 32768
                    # Before the chime or anything else can take focus: this is the window to control.
                    self.target_window = self.last_window
                    threading.Thread(target=self.on_wake, daemon=True).start()
                    self.mic = stream
                    return True
        finally:
            if self.mic is not stream:
                stream.close()
        return False

    def handle_request(self) -> None:
        mic, self.mic = self.mic, None
        self.set_state("listening", "go ahead")
        threading.Thread(target=tone, args=([660, 880],), daemon=True).start()
        wav = self.record(stream=mic, ignore_seconds=CHIME_SECONDS)
        if self.muted.is_set() or not self.is_my_voice(wav):
            return
        self.set_state("thinking", "transcribing")
        if len(self.wake_audio):
            # The detector fires a moment late, so the first word can be in the wake audio.
            clip = io.BytesIO()
            sf.write(clip, np.concatenate([self.wake_audio, voiceprint.wav_to_pcm(wav)]), SAMPLE_RATE, "PCM_16", format="WAV")
            text = without_wake_phrase(self.transcribe(clip.getvalue()))
        else:
            text = self.transcribe(wav)
        if not text:
            self.set_state("idle", "heard nothing")
            return
        self.answer(text)

    def answer(self, text: str) -> None:
        """Carry out a spoken or typed request. Typed ones work while muted, without speaking."""
        self.turns.append({"at": time.strftime("%H:%M"), "who": "you", "text": text})
        self.set_state("thinking", f"you: {text}")
        reply = self.respond(text)
        if not reply:
            return
        self.turns.append({"at": time.strftime("%H:%M"), "who": "jarvis", "text": reply})
        if self.muted.is_set():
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
        """Record the enrollment sentences. A spoken request already passed the voice check, so
        only the current user, or someone typing at this laptop, can replace the voiceprint."""
        self.speak("I'll learn your voice. After each chime, read back the sentence I say.")
        clips = []
        for sentence in voiceprint.ENROLL_SENTENCES:
            if self.stopping.is_set() or self.muted.is_set():
                return ""
            self.set_state("speaking", sentence)
            self.speak(f"Please say: {sentence}")
            self.set_state("listening", "repeat the sentence")
            tone([660, 880])
            pcm = voiceprint.wav_to_pcm(self.record(max_seconds=15))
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
            try:
                if not self.typed.empty():
                    self.target_window = self.last_window
                    self.answer(self.typed.get())
                elif self.muted.is_set():
                    self.note_window()
                    time.sleep(0.2)
                    continue
                elif not self.wait_for_wake_word():
                    continue
                else:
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
            except Exception as e:  # one failed request (a timeout, say) must not end listening
                self.set_state("error", "That took too long. Please try again."
                               if isinstance(e, httpx.TimeoutException) else f"Something failed: {e}")
                tone([330, 247])
                time.sleep(3)  # long enough to read
            self.talk_now.clear()  # a click made while busy must not start listening now
            if self.muted.is_set():
                self.set_state("muted")
            else:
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


def run_with_tray(agent: JarvisDesktop, display: hud.Hud | None) -> None:
    import pystray

    def on_state(state: str, detail: str) -> None:
        icon.icon = icon_image(state)
        icon.title = f"Jarvis: {state}" + (f" - {detail}"[:100] if detail else "")

    def quit_(icon_, _item) -> None:
        agent.stopping.set()
        agent.hush.set()
        sd.stop()
        if display:
            display.close_orbs()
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
            pystray.MenuItem("Open display", lambda _i, _m: display.open(), default=True, visible=display is not None),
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
        hud.Hud(None).open_display()
        raise SystemExit("Jarvis Desktop is already running (check the tray icon). Quit it before starting another.")
    run_at_full_speed()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="qwen3-vl:4b-instruct")
    ap.add_argument("--voice", default="bm_daniel", help="Kokoro voice ID")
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
    display: hud.Hud | None = hud.Hud(agent)
    if display.start():
        agent.on_wake = display.open
        display.open()
    else:
        display = None
    if args.no_tray:
        try:
            agent.run()
        except KeyboardInterrupt:
            agent.stopping.set()
    else:
        run_with_tray(agent, display)


if __name__ == "__main__":
    main()
