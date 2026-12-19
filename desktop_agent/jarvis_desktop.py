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
import base64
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

import actions
import memory as mem
from openjarvis.speech.voice_io import record_until_silence

SAMPLE_RATE = 16000
CHUNK = 1280  # 80 ms, the frame size openWakeWord expects
WAKE_MODEL = "hey_jarvis"
HISTORY_TURNS = 10
HISTORY_IDLE_RESET_S = 5 * 60
KEY_FILE = Path.home() / ".openjarvis" / "api-key.txt"
PERSONA = (
    "You are Jarvis, the user's personal AI assistant on their laptop. Speak like a "
    "refined British butler: calm, precise, courteous, with a light dry wit. Address the "
    "user as \"{address}\". Your reply is spoken aloud, so answer in one to three short "
    "sentences, with no lists, markdown or emoji. Use what you know about the user when "
    "it helps, without reciting it unprompted; if you don't know something about them, "
    "say so instead of guessing. Your name is simply Jarvis: never call yourself "
    "OpenJarvis or talk about the software you run on unless asked. "
    "Opening apps, websites, folders and files, finding files and summarizing are done "
    "by the laptop before a request reaches you. If you are asked to open, find, move, "
    "delete or change something, it was not done: say you didn't catch which app, site "
    "or file they meant, or that you can't do that yet. Never claim to have done it."
)
SUMMARY_PROMPT = (
    "You are Jarvis, a voice assistant. Summarize the text the user gives you in two or "
    "three short spoken sentences: the main point first, no lists or markdown."
)

# shortcut: keyword routing, not model-based intent; upgrade when a bigger model can pick tools.
SCREEN_QUESTION = re.compile(
    r"\b(screen|display|monitor|this (page|error|message|window|code|email|document|chart|"
    r"image|picture|photo|site|website|app|file|text|tab)|what am i (looking at|doing|seeing|"
    r"reading)|what('?s| is) (this|that)|read (this|that|it)|look at (this|that))\b",
    re.I,
)
VISION_PROMPT = (
    "You are Jarvis, a voice assistant. The image is a screenshot of the user's screen "
    "right now. Answer their question about it in one to three short spoken sentences, "
    "no lists or markdown. Only describe what you can actually read; if text is too "
    "small or unclear, say so instead of guessing."
)
# Smaller is faster, but qwen3.5:2b invents details below ~1280px on busy screens.
SCREEN_WIDTH = 1280
NUM_CTX = 16384  # match the server's Ollama context so the model is not reloaded


def wants_screen(text: str) -> bool:
    return bool(SCREEN_QUESTION.search(text))


def capture_screen_jpeg_b64(width: int = SCREEN_WIDTH) -> str:
    """Primary monitor, scaled down, JPEG, base64. Kept in memory only."""
    from PIL import Image, ImageGrab

    img = ImageGrab.grab().convert("RGB")
    if img.width > width:
        img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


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
        ollama_url: str = "http://127.0.0.1:11434",
        screen_width: int = SCREEN_WIDTH,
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
        self.screen_width = screen_width
        # The server's chat API takes text only, so screen questions go to Ollama directly.
        self.ollama = httpx.Client(base_url=ollama_url, timeout=httpx.Timeout(300, connect=5))
        self.voice = voice
        self.threshold = threshold
        self.on_state = on_state
        self.muted = threading.Event()
        self.stopping = threading.Event()
        self.history: list[dict] = []
        self.memory = mem.Memory()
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
                "messages": [{"role": "system", "content": self.system_prompt()}, *self.history],
                "stream": False,
                "max_tokens": 300,
            },
        )
        r.raise_for_status()
        reply = r.json()["choices"][0]["message"]["content"] or ""
        self.history.append({"role": "assistant", "content": reply})
        self.last_turn = time.time()
        return reply

    def summarize(self, text: str, label: str) -> str:
        """One-off summary; kept out of the chat history so long text doesn't crowd it."""
        r = self.http.post(
            "/v1/chat/completions",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": SUMMARY_PROMPT},
                    {"role": "user", "content": f"Summarize {label}:\n\n{text}"},
                ],
                "stream": False,
                "max_tokens": 200,
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""

    def system_prompt(self) -> str:
        prompt = PERSONA.format(address=self.memory.address)
        if known := self.memory.context():
            prompt += "\n\nWhat you know about the user:\n" + known
        return prompt

    def respond(self, text: str) -> str:
        """Memory command, laptop action, screen question, or plain chat, in that order."""
        if cmd := mem.parse(text):
            kind, arg = cmd
            if kind == "onboard":
                self.get_to_know(only_missing=False)
                return ""
            if kind == "remember":
                self.memory.remember(arg)
                return f"Noted, {self.memory.address}. I'll remember that."
            gone = self.memory.forget(arg)
            if not gone:
                return f"I don't have anything noted about {arg}, {self.memory.address}."
            return f"Done. I've forgotten {len(gone)} note{'s' if len(gone) > 1 else ''} about {arg}."
        if intent := actions.parse(text):
            return actions.run(intent, self.summarize)
        return self.answer_about_screen(text) if wants_screen(text) else self.chat(text)

    def look(self, question: str, image_b64: str) -> str:
        """Answer a question about a screenshot with the local vision model."""
        if time.time() - self.last_turn > HISTORY_IDLE_RESET_S:
            self.history = []
        r = self.ollama.post(
            "/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "think": False,
                "options": {"num_ctx": NUM_CTX, "num_predict": 200},
                "messages": [
                    {"role": "system", "content": VISION_PROMPT},
                    *self.history,
                    {"role": "user", "content": question, "images": [image_b64]},
                ],
            },
        )
        r.raise_for_status()
        reply = r.json()["message"]["content"] or ""
        # Keep the exchange as text so follow-ups ("and the second line?") have context.
        self.history += [
            {"role": "user", "content": f"(about my screen) {question}"},
            {"role": "assistant", "content": reply},
        ]
        self.history = self.history[-HISTORY_TURNS * 2 :]
        self.last_turn = time.time()
        return reply

    def answer_about_screen(self, question: str) -> str:
        """Screenshot now, then say a quick acknowledgement while the model reads it."""
        image = capture_screen_jpeg_b64(self.screen_width)
        result: dict = {}

        def work() -> None:
            try:
                result["reply"] = self.look(question, image)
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
        reply = self.respond(text)
        if self.muted.is_set() or not reply:
            return
        self.set_state("speaking", f"jarvis: {reply}")
        self.speak(reply)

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


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    ap.add_argument("--model", default="qwen3.5:2b")
    ap.add_argument("--voice", default="bm_george", help="Kokoro voice ID")
    ap.add_argument(
        "--threshold", type=float, default=0.5, help="wake sensitivity, 0-1; higher = fewer false wakes"
    )
    ap.add_argument(
        "--screen-width", type=int, default=SCREEN_WIDTH, help="screenshot width for screen questions"
    )
    ap.add_argument("--no-tray", action="store_true", help="run in the console only")
    ap.add_argument("--mic", help="microphone index or part of its name (default: first working mic)")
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
