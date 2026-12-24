"""Jarvis's brain, without audio: memory, laptop actions, screen questions and chat.

Used by Jarvis Desktop (voice, on the laptop) and by the Jarvis server's
/v1/jarvis/chat route (the phone app), so both behave the same and share
memory. Requests are answered in this order: a pending yes/no, email/calls,
model switch, memory command, laptop action, window control, screen question, plain chat.
"""

from __future__ import annotations

import base64
import ctypes
import io
import re
import threading
import time
from pathlib import Path

import httpx
import psutil

import actions
import email_reader
import memory as mem
import chat_models as models
import phone
import voiceprint
import window_control
from actions import _POLITE, normalize

HISTORY_TURNS = 10
HISTORY_IDLE_RESET_S = 5 * 60
# Short on purpose: qwen3.5:2b got 3 of 24 simple facts wrong with a long butler
# persona prompt and 0 of 24 with this one. (Jarvis now uses qwen3-vl:4b-instruct:
# 20 of 20 on harder questions where qwen3.5:2b got 16.) How to address the user comes from memory.
PERSONA = (
    "You are Jarvis, a helpful assistant. Answer in one or two short sentences, using "
    "digits for numbers. Never say you opened, found, sent or changed anything. "
    "The user's words come from speech recognition, so some may be wrong: answer what they "
    "most likely meant, and if you can't tell, ask them to say it again."
)
MAIL_PROMPT = (
    "You are Jarvis, a voice assistant. The user asked you to check their email for "
    "\"{topic}\". Below are the matching emails from the past week, newest first. In two "
    "to four short spoken sentences, tell them which ones matter and the key details "
    "(who, what, price, place, date). If none really match, say so. No lists or markdown."
)
SUMMARY_PROMPT = (
    "You are Jarvis, a voice assistant. Summarize the text the user gives you in two or "
    "three short spoken sentences: the main point first, no lists or markdown."
)

# Questions about the user. Models that may not see personal data never get these.
ABOUT_USER = re.compile(
    r"\b(who (am i|i am)|about me|know me|remember me|my|mine|myself|(am|do|did|have|should|was) i|"
    r"i (am|was|have|like|love|live|work|study|go))\b|\bi'(m|ve)\b",
    re.I,
)

# Questions about the laptop's health; these get its live readings.
ABOUT_LAPTOP = re.compile(
    r"\b(memory (percent\w*|usage|use|full|high)|(using|out of|much|all|full|high) (\w+ )?memory|ram|cpu|processor|"
    r"disk|storage|battery|(laptop|computer|pc)\b.*\b(slow|hot|lag\w*|doing|using))\b",
    re.I,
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
# Smaller is faster, but small models invent details below ~1280px on busy screens.
SCREEN_WIDTH = 1280
NUM_CTX = 16384  # match the server's Ollama context so the model is not reloaded


# "..., and call me back when you're done": do the job in the background, then phone the user.
_CALLBACK = re.compile(
    r"[ ,]*(?:and )?(?:then )?(?:call|ring|phone) me(?: back)?(?: when| once| after| as soon as)"
    r"(?: (?:you'?re|you are|you have|you've|it'?s|that'?s|it is))? (?:done|finished|ready|through)$"
)
_MAIL_WORDS = r"(?:e-?mails?|inbox|gmail|mail)"
_EMAIL = [
    re.compile(_POLITE + r"(?:please )?(?:check|look through|go through|search|look in|scan|read|dig through)"
               r"(?: (?:my|the))? " + _MAIL_WORDS + r"(?:(?: and)? (?:for|about|and find|to find|find|and look for|"
               r"and see if there are|and see if i have))?(?: me)?(.*)$"),
    re.compile(_POLITE + r"(?:please )?(?:find|look for|search for|get)(?: me)? (.+?) in my " + _MAIL_WORDS + r"$"),
    re.compile(_POLITE + r"(?:do i have |are there |did i get )?any (?:new )?" + _MAIL_WORDS + r" ((?:about|from|with|for) .+)$"),
]
_CALL = re.compile(
    _POLITE + r"(?:please )?(?:call|ring|phone) (me|myself|[a-z][a-z' ]*?)(?: (?:back|now|right now))?"
    r"(?: and (?:tell|say to|let) (?:him|her|them|me)(?: know)?(?: that)? (.+))?$"
)
_YES = {"yes", "yeah", "yep", "yes please", "do it", "go ahead", "call them", "click it", "confirm", "sure", "ok", "okay"}
_NO = {"no", "nope", "cancel", "don't", "never mind", "no thanks"}
PENDING_TTL_S = 120


def parse_request(text: str) -> tuple[str, dict, bool] | None:
    """('email', {topic, sender}, callback) | ('call', {who, message}, False) | None."""
    t = normalize(text)
    callback = bool(_CALLBACK.search(t))
    t = _CALLBACK.sub("", t).strip(" ,")
    for pattern in _EMAIL:
        if m := pattern.match(t):
            rest = m.group(1).strip()
            sender = ""
            if f := re.search(r"\bfrom (.+)$", rest):
                sender, rest = f.group(1).strip(), rest[: f.start()].strip()
            if rest.startswith("from "):
                sender, rest = rest[5:], ""
            rest = re.sub(r"^(?:about|with|for|on) ", "", rest)
            topic = re.sub(r"^(?:any |the |some |all |my )*(?:new |recent |latest )?", "", rest).strip()
            topic = re.sub(r"^(?:e-?mails?|messages)(?: (?:about|on|for))?\s*", "", topic).strip()
            return ("email", {"topic": topic, "sender": sender}, callback)
    if not callback and (m := _CALL.match(t)):
        who = m.group(1).strip()
        if who in ("it", "this", "that", "him", "her", "them"):
            return None
        return ("call", {"who": who, "message": (m.group(2) or "").strip()}, False)
    return None


def wants_screen(text: str) -> bool:
    return bool(SCREEN_QUESTION.search(text))


def clock() -> str:
    return time.strftime("\n\nIt is now %A, %B %d, %Y, %I:%M %p on the user's laptop.")


class _MemoryCounters(ctypes.Structure):  # Windows' PROCESS_MEMORY_COUNTERS
    _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
        (n, ctypes.c_size_t) for n in ("peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "private", "peak_private")]


def memory_by_program() -> dict[str, int]:
    """Bytes each program has claimed. psutil takes 4 s for this, and the working set misses AI models."""
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    used: dict[str, int] = {}
    for p in psutil.process_iter(["name"]):
        if not (handle := k.OpenProcess(0x1000, False, p.pid)):  # query only; system processes refuse
            continue
        m = _MemoryCounters(cb=ctypes.sizeof(_MemoryCounters))
        if k.K32GetProcessMemoryInfo(ctypes.c_void_p(handle), ctypes.byref(m), m.cb):
            name = (p.info["name"] or "unknown").removesuffix(".exe")
            name = "Jarvis's own local AI model" if name == "llama-server" else name
            used[name] = used.get(name, 0) + m.private
        k.CloseHandle(ctypes.c_void_p(handle))
    return used


def laptop_status() -> str:
    """Live memory, processor, disk and battery readings, and the programs using the most memory."""
    top = sorted(memory_by_program().items(), key=lambda x: -x[1])[:5]
    ram, battery = psutil.virtual_memory(), psutil.sensors_battery()
    return (
        f"\n\nThe user's laptop right now (here \"memory\" means RAM): memory {ram.percent:.0f}% used of "
        f"{ram.total / 2**30:.0f} GB, processor {psutil.cpu_percent(0.2):.0f}%, "
        f"disk {psutil.disk_usage(str(Path.home().anchor)).percent:.0f}% full"
        + (f", battery {battery.percent:.0f}%" if battery else "")
        + ". Most memory: " + ", ".join(f"{n} {b / 2**30:.1f} GB" for n, b in top)
        + ". The question may give an older or misheard number; use these."
    )


def is_personal(text: str) -> bool:
    """Questions about the user or their laptop: never for a model that may not see personal data."""
    return bool(ABOUT_USER.search(text) or ABOUT_LAPTOP.search(text))


def is_private(text: str) -> bool:
    """True for requests whose answers hold screen, email, file or memory content."""
    return bool(text.startswith("(about my screen)") or wants_screen(text) or parse_request(text)
                or mem.parse(text) or actions.parse(text) or window_control.parse(text))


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
        self.pending: dict | None = None  # a call or risky click, waiting for "yes"
        self.last_model = ""  # the model that answered the previous chat turn
        self.shared_from = 0  # phone messages before this one are not sent to NVIDIA
        self.target_window = 0  # the window to control; Jarvis Desktop sets it on "Hey Jarvis"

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

    def system_prompt(self, text: str = "") -> str:
        prompt = PERSONA.format(address=self.memory.address)
        if known := self.memory.context():
            prompt += "\n\nWhat you know about the user:\n" + known
        if ABOUT_LAPTOP.search(text):
            prompt += laptop_status()
        return prompt + clock()  # last, so Ollama can reuse its work on the part above

    def shareable_history(self, model: models.Model, given: list[dict] | None) -> list[dict]:
        """Earlier turns a cloud model may see: never screen, email, file or memory turns.

        A model that may not see personal data also gets nothing from before it was
        switched on, because earlier answers can quote the user's notes.
        """
        if not model.personal:
            if self.last_model != model.key:
                self.history = []
                self.shared_from = len(given or [])
            if given is not None:
                if len(given) < self.shared_from:  # a new conversation on the phone
                    self.shared_from = 0
                given = given[self.shared_from :]
        out: list[dict] = []
        private = True  # also drops an answer whose question was cut off
        for m in self._history(given):
            if m["role"] == "user":
                private = is_private(m["content"]) or (
                    not model.personal and is_personal(m["content"]))
            if not private and m["content"].strip():
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def chat(self, text: str, history: list[dict] | None = None) -> str:
        """Answer with the chosen model; if a cloud model fails, say so and answer locally."""
        model = models.current()
        if model is models.LOCAL:
            self.last_model = model.key
            return self.chat_local(text, history)
        earlier = self.shareable_history(model, history)
        if not model.personal and is_personal(text):
            self.last_model = model.key
            return self.chat_local(text, history)
        try:
            reply = models.ask(model, self.system_prompt(text) if model.personal else PERSONA + clock(),
                               [*earlier, {"role": "user", "content": text}])
        except models.ModelError as e:
            self.last_model = models.LOCAL.key
            return f"{model.label} didn't answer because {e}, so this is the local model. " + self.chat_local(text, history)
        self.last_model = model.key
        self._keep(history, text, reply)
        return reply

    def chat_local(self, text: str, history: list[dict] | None = None) -> str:
        r = self.http.post(
            "/v1/chat/completions",
            json={
                "model": self.model,
                "messages": [
                    {"role": "system", "content": self.system_prompt(text)},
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

    def one_off(self, system: str, user: str, max_tokens: int = 200) -> str:
        """A single model call kept out of the chat history, so long text doesn't crowd it."""
        r = self.http.post(
            "/v1/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "stream": False,
                "max_tokens": max_tokens,
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""

    def summarize(self, text: str, label: str) -> str:
        return self.one_off(SUMMARY_PROMPT, f"Summarize {label}:\n\n{text}")

    # -- email and calls -----------------------------------------------------
    def check_email(self, topic: str, sender: str = "") -> str:
        what = topic or (f"mail from {sender}" if sender else "anything new")
        mails = email_reader.search(topic, sender)
        if not mails:
            return f"I found no emails about {what} from the past week, {self.memory.address}."
        return self.one_off(MAIL_PROMPT.format(topic=what), email_reader.digest(mails), max_tokens=250)

    def call_me_when_done(self, job, label: str) -> str:
        """Run job() in the background, then phone the user with its result."""
        _, my_number = phone.resolve("me")  # fail now, not after the work, if calls aren't set up

        def run() -> None:
            try:
                result = job()
            except Exception as e:
                result = f"I'm afraid I couldn't finish {label}: {e}"
            try:
                phone.call(my_number, f"Hello {self.memory.address}, it's Jarvis. {result}")
                print(f"  called you back about {label}", flush=True)
            except Exception as e:
                print(f"  call back failed: {e}\n  result was: {result}", flush=True)

        threading.Thread(target=run, daemon=True).start()
        return f"Right away, {self.memory.address}. I'll call you when I'm done."

    def request_call(self, who: str, message: str) -> str:
        name, number = phone.resolve(who)
        user = self.memory.profile.get("name") or "the person I work for"
        if name == "you":
            phone.call(number, f"Hello {self.memory.address}, it's Jarvis. {message or 'You asked me to call you.'}")
            return f"Calling you now, {self.memory.address}."
        spoken = (f"Hello, this is Jarvis, an AI assistant calling for {user}. "
                  + (message if message else f"{user} asked me to call. Please call them back."))
        about = f" and say: {message}" if message else ""

        def place() -> str:
            phone.call(number, spoken)
            return f"Calling {name} now."

        return self.ask_first(f"Shall I call {name}{about}? Say yes to confirm.", place, "Very well, I won't call.")

    def ask_first(self, question: str, run, cancelled: str) -> str:
        """Hold run() until the user says yes; returns the question to ask."""
        self.pending = {"run": run, "cancelled": cancelled, "at": time.time()}
        return question

    def confirm(self, text: str) -> str | None:
        """Answer to a "Say yes to confirm" question; anything else drops it."""
        pending, self.pending = self.pending, None
        if not pending or time.time() - pending["at"] > PENDING_TTL_S:
            return None
        answer = normalize(text).strip(" .!")
        if answer in _YES:
            try:
                return pending["run"]()
            except Exception as e:
                return f"I'm afraid that didn't work: {e}"
        if answer in _NO:
            return pending["cancelled"]
        return None  # something else entirely: drop it and handle the new request normally

    def control_window(self, intent: tuple[str, str]) -> str:
        """Type, press, click or scroll in the window that was in front when the user spoke."""
        hwnd = self.target_window or window_control.foreground_window()
        try:
            return window_control.run(intent, hwnd)
        except window_control.NeedsConfirmation as q:
            return self.ask_first(str(q), lambda: window_control.run(intent, hwnd, confirmed=True), "All right, I won't.")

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

    def learn_voice(self) -> str:
        """Voice recognition is for the laptop microphone; the phone is protected by the API key."""
        return (f"I learn your voice through the laptop microphone, {self.memory.address}. "
                "Say \"Hey Jarvis, learn my voice\" there.")

    def forget_voice(self) -> str:
        return "Say \"Hey Jarvis, forget my voice\" on the laptop, where I listen for it."

    def respond(self, text: str, history: list[dict] | None = None) -> str:
        """Pending yes/no, email/calls, model switch, memory, laptop action, window control, screen question, chat."""
        if self.pending and (reply := self.confirm(text)) is not None:
            return reply
        if req := parse_request(text):
            kind, args, callback = req
            try:
                if kind == "call":
                    return self.request_call(args["who"], args["message"])
                job = lambda: self.check_email(args["topic"], args["sender"])  # noqa: E731
                return self.call_me_when_done(job, "checking your email") if callback else job()
            except LookupError as e:  # not set up, or not an approved number
                return str(e)
            except Exception as e:  # Gmail or Twilio trouble: say so instead of crashing the listener
                print(f"  {kind} failed: {e!r}", flush=True)
                return f"I'm afraid that didn't work, {self.memory.address}: {e}"
        if voice_cmd := voiceprint.parse_command(text):
            return self.learn_voice() if voice_cmd == "learn" else self.forget_voice()
        if model_cmd := models.parse(text):
            return models.run(model_cmd)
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
        if intent := window_control.parse(text):
            try:
                return self.control_window(intent)
            except LookupError as e:  # refused window, no such button, password box
                return str(e)
        if wants_screen(text):
            return self.answer_about_screen(text, history)
        return self.chat(text, history)
