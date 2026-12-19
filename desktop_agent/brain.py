"""Jarvis's brain, without audio: memory, laptop actions, screen questions and chat.

Used by Jarvis Desktop (voice, on the laptop) and by the Jarvis server's
/v1/jarvis/chat route (the phone app), so both behave the same and share
memory. Requests are answered in this order: memory command, laptop action,
screen question, plain chat.
"""

from __future__ import annotations

import base64
import io
import re
import time

import httpx

import actions
import memory as mem

HISTORY_TURNS = 10
HISTORY_IDLE_RESET_S = 5 * 60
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


class Brain:
    def __init__(
        self,
        server: str,
        api_key: str,
        model: str,
        ollama_url: str = "http://127.0.0.1:11434",
        screen_width: int = SCREEN_WIDTH,
    ) -> None:
        self.http = httpx.Client(
            base_url=server.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(300, connect=5),
        )
        self.model = model
        self.screen_width = screen_width
        # The server's chat API takes text only, so screen questions go to Ollama directly.
        self.ollama = httpx.Client(base_url=ollama_url, timeout=httpx.Timeout(300, connect=5))
        self.history: list[dict] = []  # Jarvis Desktop's own conversation
        self.memory = mem.Memory()
        self.last_turn = 0.0

    def _history(self, given: list[dict] | None) -> list[dict]:
        """The caller's history (phone app) or Jarvis Desktop's own, reset after a quiet spell."""
        if given is not None:
            return given[-HISTORY_TURNS * 2 :]
        if time.time() - self.last_turn > HISTORY_IDLE_RESET_S:
            self.history = []
        return self.history

    def _keep(self, given: list[dict] | None, user: str, reply: str) -> None:
        if given is None:
            self.history = (self.history + [{"role": "user", "content": user},
                                            {"role": "assistant", "content": reply}])[-HISTORY_TURNS * 2 :]
            self.last_turn = time.time()

    def system_prompt(self) -> str:
        prompt = PERSONA.format(address=self.memory.address)
        if known := self.memory.context():
            prompt += "\n\nWhat you know about the user:\n" + known
        return prompt

    def chat(self, text: str, history: list[dict] | None = None) -> str:
        r = self.http.post(
            "/v1/chat/completions",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": self.system_prompt()},
                    *self._history(history),
                    {"role": "user", "content": text},
                ],
                "stream": False,
                "max_tokens": 300,
            },
        )
        r.raise_for_status()
        reply = r.json()["choices"][0]["message"]["content"] or ""
        self._keep(history, text, reply)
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

    def look(self, question: str, image_b64: str, history: list[dict] | None = None) -> str:
        """Answer a question about a screenshot with the local vision model."""
        r = self.ollama.post(
            "/api/chat",
            json={
                "model": self.model,
                "stream": False,
                "think": False,
                "options": {"num_ctx": NUM_CTX, "num_predict": 200},
                "messages": [
                    {"role": "system", "content": VISION_PROMPT},
                    *self._history(history),
                    {"role": "user", "content": question, "images": [image_b64]},
                ],
            },
        )
        r.raise_for_status()
        reply = r.json()["message"]["content"] or ""
        # Keep the exchange as text so follow-ups ("and the second line?") have context.
        self._keep(history, f"(about my screen) {question}", reply)
        return reply

    def answer_about_screen(self, question: str, history: list[dict] | None = None) -> str:
        return self.look(question, capture_screen_jpeg_b64(self.screen_width), history)

    def onboard(self) -> str:
        """The questions are asked out loud, so only Jarvis Desktop can run them."""
        return (f"I ask those out loud on the laptop, {self.memory.address}. "
                "Say \"Hey Jarvis, get to know me\" there.")

    def respond(self, text: str, history: list[dict] | None = None) -> str:
        """Memory command, laptop action, screen question, or plain chat, in that order."""
        if cmd := mem.parse(text):
            kind, arg = cmd
            if kind == "onboard":
                return self.onboard()
            if kind == "remember":
                self.memory.remember(arg)
                return f"Noted, {self.memory.address}. I'll remember that."
            gone = self.memory.forget(arg)
            if not gone:
                return f"I don't have anything noted about {arg}, {self.memory.address}."
            return f"Done. I've forgotten {len(gone)} note{'s' if len(gone) > 1 else ''} about {arg}."
        if intent := actions.parse(text):
            return actions.run(intent, self.summarize)
        if wants_screen(text):
            return self.answer_about_screen(text, history)
        return self.chat(text, history)
