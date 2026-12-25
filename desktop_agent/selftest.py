"""Self-test for Jarvis Desktop without a microphone.

Kokoro (via the running Jarvis server) speaks a few phrases; each is fed through
the wake word detector, and one full request goes through transcribe -> chat.
Needs the Jarvis server running. --vision also checks screen reading (slow on CPU);
--window opens a small test window for a few seconds and types into it.

    .venv\\Scripts\\python.exe desktop_agent\\selftest.py
    .venv\\Scripts\\python.exe desktop_agent\\selftest.py --vision
"""

from __future__ import annotations

import base64
import io
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
import actions  # noqa: E402
import memory  # noqa: E402
import chat_models as models  # noqa: E402
import hud  # noqa: E402
import voiceprint  # noqa: E402
import window_control  # noqa: E402
from brain import ABOUT_LAPTOP, Brain  # noqa: E402
from jarvis_desktop import (  # noqa: E402
    CHUNK,
    KEY_FILE,
    WAKE_MODEL,
    JarvisDesktop,
    for_speech,
    sentences,
    wants_screen,
    without_wake_phrase,
)


def to_16k_int16(wav: bytes) -> np.ndarray:
    data, sr = sf.read(io.BytesIO(wav), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    data = resample_poly(data, 16000, sr)
    # Pad with silence so the detector sees the phrase end.
    data = np.concatenate([np.zeros(8000), data, np.zeros(16000)])
    return (np.clip(data, -1, 1) * 32767).astype(np.int16)


def peak_score(agent: JarvisDesktop, pcm: np.ndarray) -> float:
    agent.wake.reset()
    scores = [
        agent.wake.predict(pcm[i : i + CHUNK])[WAKE_MODEL]
        for i in range(0, len(pcm) - CHUNK, CHUNK)
    ]
    return max(scores)


def check_vision(agent: JarvisDesktop) -> bool:
    """A made-up error dialog with known text; the reply must mention it."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1024, 640), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((150, 180, 874, 460), outline="black", width=4)
    d.text((190, 220), "Error", fill="red", font=ImageFont.load_default(size=56))
    d.text((190, 320), "File not found: budget.xlsx", fill="black", font=ImageFont.load_default(size=40))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    t = time.time()
    reply = agent.look("What does this error say?", base64.b64encode(buf.getvalue()).decode())
    ok = "budget" in reply.lower() or "not found" in reply.lower()
    print(f"{'PASS' if ok else 'FAIL'}  vision {time.time() - t:.0f}s: {reply!r}")
    return ok


def check_actions() -> None:
    """Phase 3 parsing and resolution; nothing is launched (startfile is faked)."""
    p = actions.parse
    assert p("Open Chrome and Word.") == actions.Intent("open", ["chrome", "word"])
    assert p("Hey Jarvis, can you please open up my downloads folder?").targets == ["downloads folder"]
    assert p("Go to github.com.").targets == ["github.com"]
    assert p("Find my resume PDF.") == actions.Intent("find", ["resume pdf"])
    assert p("Summarize what I copied.").kind == "summarize_clipboard"
    assert p("Summarize the file meeting notes").targets == ["meeting notes"]
    for q in ["How do I open a PDF?", "What's on my screen?", "Summarize this page", "Open this file",
              "Tell me a joke", "What is the capital of France?"]:
        assert p(q) is None, q

    launched: list[str] = []
    reply = actions.run(p("open chrome, word and notepad"), lambda *_: "", launched.append)
    assert len(launched) == 3 and reply.startswith("Opening Google Chrome, Word and Notepad"), reply
    launched.clear()
    reply = actions.run(p("open the command prompt"), lambda *_: "", launched.append)
    assert not launched and "won't open" in reply, reply
    reply = actions.run(p("open zzqx nonexistent thing"), lambda *_: "", launched.append)
    assert not launched and "couldn't find" in reply, reply
    assert actions.run(p("open downloads"), lambda *_: "", launched.append) == "Opening your downloads folder."
    fake_apps = {"ollama": actions.Path("Ollama.lnk"), "word": actions.Path("Word.lnk")}
    assert actions.sounds_like_app("olamo", fake_apps)[0] == "ollama"  # speech-to-text mishearing
    assert actions.sounds_like_app("oh lama", fake_apps)[0] == "ollama"
    assert actions.sounds_like_app("banana", fake_apps) is None
    assert all(actions.inside_user_folders(r) for r in actions.user_roots())
    assert not actions.inside_user_folders(actions.Path("C:/Windows/System32/cmd.exe"))
    print("PASS  laptop actions (parsing, app matching, safety)")


def check_models(agent: JarvisDesktop) -> None:
    """Switching, keys, what cloud models may see, and the local fallback. Calls no cloud model."""
    p = lambda t: (c := models.parse(t)) and (c[0], c[1] and c[1].key)  # noqa: E731
    for text, want in {
        "Switch to Claude.": "claude", "Hey Jarvis, switch to cloud": "claude", "use opus": "claude",
        "Change the model to Nvidia": "nvidia", "switch to Lightning": "lightning",
        "Switch back to the local model": "local", "switch to Olamo": "local",
        "Lightning": "lightning", "So I switch to an Emotron Lightning": "lightning", "Claude.": "claude",
    }.items():
        assert p(text) == ("switch", want), (text, p(text))
    for text in ["next model", "Switch models.", "change the model"]:
        assert p(text) == ("next", None), text
    assert p("What model are you using?") == p("which models do you have") == ("which", None)
    for text in ["switch to Chrome", "Use the calculator", "What is a language model?", "open Claude", "go to google", "Fast.", "What is lightning?",
                 "How do I switch to a new school?"]:
        assert p(text) is None, text

    keys, ask, look_local = models.KEYS_FILE, models.ask, agent.chat_local
    sent: list = []
    try:
        with tempfile.TemporaryDirectory() as d:
            models.KEYS_FILE = Path(d) / "keys.env"
            models.KEYS_FILE.write_text("# note\nANTHROPIC_API_KEY=\nNVIDIA_API_KEY = 'nv-test'\n", encoding="utf-8-sig")
            assert models.api_key("NVIDIA_API_KEY") == "nv-test"
            assert "needs a key" in agent.respond("switch to claude") and models.current() is models.LOCAL
            models.KEYS_FILE.write_text("ANTHROPIC_API_KEY=a\nNVIDIA_API_KEY=n\n", encoding="utf-8")
            assert agent.respond("next model") == "Switched to Claude Opus 5.6."

            models.ask = lambda m, system, msgs: sent.append((m.key, system, msgs)) or "cloud reply"
            agent.chat_local = lambda text, history=None: "local reply"
            agent.system_prompt = lambda text="": "NOTES"
            phone = [{"role": "user", "content": "tell me a joke"}, {"role": "assistant", "content": "joke"},
                     {"role": "user", "content": "check my email"}, {"role": "assistant", "content": "SECRET"}]
            assert agent.chat("hi", phone) == "cloud reply"
            assert sent[-1] == ("claude", "NOTES", phone[:2] + [{"role": "user", "content": "hi"}]), sent[-1]
            agent.respond("switch to nvidia")
            agent.chat("hi", phone)
            assert "NOTES" not in sent[-1][1] and len(sent[-1][2]) == 1, sent[-1]  # nothing from before the switch
            agent.chat("more", phone + [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "yo"}])
            assert [m["content"] for m in sent[-1][2]] == ["hi", "yo", "more"], sent[-1]

            assert "It is now " in sent[-1][1]
            count = len(sent)
            for q in ["Who am I?", "What do you know about me?", "What's my major?", "Why is the CPU so high?"]:
                assert agent.chat(q, []) == "local reply" and len(sent) == count, q  # never sent to NVIDIA
            agent.chat("tell me a joke", [{"role": "user", "content": "Who am I?"}, {"role": "assistant", "content": "SECRET"}])
            assert "SECRET" not in str(sent[-1]) and len(sent) == count + 1, sent[-1]

            def broken(*_):
                raise models.ModelError("its key was rejected")

            models.ask = broken
            assert agent.chat("hi", []).endswith("this is the local model. local reply")
            agent.respond("switch to local")
    finally:
        models.KEYS_FILE, models.ask, agent.chat_local = keys, ask, look_local
        agent.__dict__.pop("system_prompt", None)
    print("PASS  model switching (commands, keys, privacy, fallback)")


def check_laptop_questions(agent: JarvisDesktop) -> None:
    """Questions about the laptop get its live readings; others don't."""
    for q in ["Why is my memory percentage at 96%", "What is using all the memory?", "How much RAM is free?",
              "Why is my laptop so slow?", "How's the battery?"]:
        assert ABOUT_LAPTOP.search(q), q
    for q in ["What's a good memory trick?", "Tell me a joke", "Which laptop should I buy?"]:
        assert not ABOUT_LAPTOP.search(q), q
    t = time.time()
    prompt = agent.system_prompt("Why is my memory so full? memory percentage")
    assert "Most memory: " in prompt and "Most memory: " not in agent.system_prompt("Tell me a joke")
    print(f"PASS  laptop questions get live readings ({time.time() - t:.1f}s)")


def check_speaking() -> None:
    """Sentences play in order, starting before the last is made, and stop when asked."""
    agent = JarvisDesktop("http://127.0.0.1:8000", "x", "m", "v", 0.5)
    made, played = [], []

    def synthesize(text):
        time.sleep(0.05)
        made.append(text)
        return text, 1

    def play(data, _sr):
        played.append((data, len(made)))
        if stop_after == len(played):
            agent.hush.set()
        time.sleep(0.05)

    agent.synthesize, agent.play = synthesize, play
    said = [f"This is sentence number {n}." for n in range(4)]
    stop_after = 0
    agent.speak(" ".join(said))
    assert [p[0] for p in played] == said and played[0][1] < 4, played
    played.clear()
    stop_after = 2
    agent.speak(" ".join(said))
    assert len(played) == 2, played
    print("PASS  speaking sentence by sentence, and stopping")


def check_display(agent: JarvisDesktop) -> None:
    """The display's page, live state and buttons, and that other websites can't use them."""
    import httpx

    display = hud.Hud(agent, port=8012)
    assert display.start(), "port 8012 is in use"
    display.refresh()
    web = httpx.Client(base_url="http://127.0.0.1:8012")
    ours = {"X-Jarvis": "1"}
    try:
        assert "Jarvis display" in web.get("/").text and web.get("/orb").status_code == 200
        state = web.get("/state").json()
        assert [m["key"] for m in state["models"]] == ["local", "claude", "nvidia", "lightning"] and state["links"][0]["ok"]
        assert "KEY" not in web.get("/state").text and "sk-ant" not in web.get("/state").text
        assert web.get("/state", headers={"Host": "evil.example"}).status_code == 403
        assert web.post("/do", json={"act": "say", "text": "x"}).status_code == 403 and agent.typed.empty()
        assert web.post("/do", headers=ours, content=b"[]").status_code == 400
        web.post("/do", headers=ours, json={"act": "say", "text": " what model are you using? "})
        assert agent.typed.get(timeout=1) == "what model are you using?"
        web.post("/do", headers=ours, json={"act": "talk"})
        assert agent.talk_now.is_set()
    finally:
        agent.talk_now.clear()
        display.server.shutdown()
        display.server.server_close()
    # Extra monitors: opened once each, redone when one is plugged in or unplugged.
    shown, closed, real = [], [], hud.extra_monitors
    display.show_orb, display.close_orbs = lambda n, rect: shown.append((n, rect)), lambda: closed.append(1)
    left, right = (-2560, 0, 0, 1440), (1920, 0, 3840, 1080)
    try:
        for now, want, closes in [([left, right], [(1, left), (2, right)], 1), ([left, right], [(1, left), (2, right)], 1), ([right], [(1, right)], 2), ([], [], 3)]:
            hud.extra_monitors = lambda now=now: now
            shown.clear()
            display.show_orbs()
            assert shown == want and len(closed) == closes, (now, shown, closed)
    finally:
        hud.extra_monitors = real
    agent.muted.set()  # typed requests are answered on screen, silently, while muted
    agent.answer("what model are you using?")
    agent.muted.clear()
    assert [t["who"] for t in agent.turns] == ["you", "jarvis"] and all(m.label in agent.turns[-1]["text"] for m in models.MODELS), agent.turns
    agent.turns.clear()
    print("PASS  display (live state, buttons, refuses other websites)")


def check_window_control(agent: JarvisDesktop) -> None:
    """Parsing, safety rules and the yes/no flow; no real window is touched (run is faked)."""
    p = window_control.parse
    assert p("Hey Jarvis, type Hello World.") == ("type", "Hello World.")
    assert p("Press control plus S.") == ("keys", "ctrl+s")
    assert p("press page down") == ("keys", "page down") and p("hit enter") == ("keys", "enter")
    assert p("Press the send button.") == ("click", "send") and p("Click on Save.") == ("click", "save")
    assert p("Scroll down a bit.") == ("scroll", "down") and p("What can I click?") == ("list", "")
    for q in ["Open Chrome", "What's on my screen?", "Tell me a joke", "Call mom", "Typically, how long is a day?"]:
        assert p(q) is None, q
    assert window_control.RISKY_NAMES.search("Send") and not window_control.RISKY_NAMES.search("Bold")
    for exe in ["WindowsTerminal.exe", "powershell.exe", "cmd.exe", "python.exe", "LockApp.exe", "KeePassXC.exe"]:
        assert window_control._BLOCKED_PROCESSES.match(exe), exe
    assert not window_control._BLOCKED_PROCESSES.match("notepad.exe")
    assert "don't see a window" in str(_raises(lambda: window_control.check_window(0)))

    real_run, done = window_control.run, []

    def fake_run(intent, hwnd, confirmed=False):
        if intent[0] == "click" and not confirmed:
            raise window_control.NeedsConfirmation("Shall I click Send in Mail? Say yes to confirm.")
        done.append(intent)
        return "Clicked Send."

    window_control.run = fake_run
    try:
        assert agent.respond("Click send").startswith("Shall I click Send") and not done
        assert agent.respond("yes") == "Clicked Send." and done == [("click", "send")]
        agent.respond("Click send")
        assert agent.respond("no") == "All right, I won't." and len(done) == 1
    finally:
        window_control.run = real_run
    print("PASS  window control (parsing, refusals, yes/no)")


def check_window_live() -> bool:
    """Types into a throwaway window this test makes, never one of the user's, and reads it back.

    (Notepad is not used: on Windows 11 a new Notepad opens as a tab in the user's own Notepad.)
    """
    import threading
    import tkinter as tk

    ready, result = threading.Event(), {}

    def window() -> None:
        root = tk.Tk()
        root.title("Jarvis selftest")
        box = tk.Text(root, width=40, height=4)
        box.pack()
        root.after(100, lambda: (box.focus_force(), result.update(hwnd=int(root.wm_frame(), 16)), ready.set()))
        root.after(8000, root.destroy)  # safety net
        result["root"], result["box"] = root, box
        root.mainloop()

    threading.Thread(target=window, daemon=True).start()
    if not ready.wait(5):
        print("FAIL  live window: the test window didn't open")
        return False
    hwnd, root, box = result["hwnd"], result["root"], result["box"]
    try:
        time.sleep(0.3)
        window_control.bring_to_front(hwnd)  # check_window would refuse it: it's a python.exe window
        window_control.type_text("Jarvis was here, 3 times! (OK?)")
        time.sleep(0.5)
        text = box.get("1.0", "end").strip()
        ok = text == "Jarvis was here, 3 times! (OK?)"
        print(f"{'PASS' if ok else 'FAIL'}  live window: typed {text!r}")
        return ok
    finally:
        root.after(0, root.destroy)


def check_voice(agent: JarvisDesktop, say) -> bool:
    """Enroll one Kokoro voice on a throwaway voiceprint; that voice must pass, others must not."""
    import tempfile

    assert voiceprint.parse_command("Hey Jarvis, learn my voice.") == "learn"
    assert voiceprint.parse_command("Forget my voice") == "forget"
    assert voiceprint.parse_command("Remember that my exam is Friday") is None
    assert "laptop" in Brain.learn_voice(agent)  # what the phone hears

    real, agent.voiceprint = agent.voiceprint, voiceprint.Voiceprint(Path(tempfile.mkdtemp()) / "voiceprint.json")
    try:
        agent.wake_audio = voiceprint.wav_to_pcm(say("Hey Jarvis.", "bm_george"))
        assert agent.is_my_voice(say("Anyone at all.", "bf_emma"))  # nobody enrolled yet: everyone passes
        agent.voiceprint.enroll([voiceprint.wav_to_pcm(say(s, "bm_george")) for s in voiceprint.ENROLL_SENTENCES])
        assert voiceprint.Voiceprint(agent.voiceprint.path).enrolled  # saved to disk
        ok = True
        for voice, should_pass in [("bm_george", True), ("bm_lewis", False), ("bm_fable", False),
                                   ("am_michael", False), ("bf_emma", False)]:
            agent.wake_audio = voiceprint.wav_to_pcm(say("Hey Jarvis.", voice))
            passed = agent.is_my_voice(say("Open my downloads folder, please.", voice))
            ok &= passed == should_pass
        print(f"{'PASS' if ok else 'FAIL'}  voice recognition (only the enrolled voice gets through)")
        return ok
    finally:
        agent.voiceprint = real


def check_email_and_calls(agent: JarvisDesktop) -> None:
    """Parsing, encryption, Twilio request shape and the call rules, with fake accounts."""
    import json
    import tempfile
    import threading

    import accounts
    import email_reader
    import httpx
    import phone
    from brain import parse_request

    p = parse_request
    assert p("Hey Jarvis, look through my email and find me new listings and call me back when you're done.") == (
        "email", {"topic": "listings", "sender": ""}, True)
    assert p("Check my email for apartment listings") == ("email", {"topic": "apartment listings", "sender": ""}, False)
    assert p("Any emails from Professor Smith?") == ("email", {"topic": "", "sender": "professor smith"}, False)
    assert p("Find the internship offer in my inbox") == ("email", {"topic": "internship offer", "sender": ""}, False)
    assert p("Call mom and tell her I'll be late.") == ("call", {"who": "mom", "message": "i'll be late"}, False)
    assert p("Call me") == ("call", {"who": "me", "message": ""}, False)
    for q in ["What is email?", "Open Outlook", "Who should I call about my sink?", "Tell me a joke"]:
        assert p(q) is None, q
    assert accounts.phone_number("(410) 555-0123") == "+14105550123"
    assert accounts.unprotect(accounts.protect("s3cret pass")) == "s3cret pass"
    assert 'Say voice="Polly.Brian">Tom &amp; Jerry &lt;3' in phone.twiml("Tom & Jerry <3")
    q = email_reader.gmail_query("listings", "zillow")
    assert q == "listings from:(zillow) newer_than:7d -in:sent -in:chats", q
    mail = email_reader.parse_message(
        b"From: =?utf-8?q?Zillow?= <a@b.com>\r\nSubject: New listing: 2 bed\r\nDate: Fri, 18 Dec 2026 10:00:00 -0500\r\n"
        b"Content-Type: text/html\r\n\r\n<p>2 bed, <b>$1,450</b>/mo near campus</p>")
    assert mail.sender.startswith("Zillow") and "$1,450" in mail.text and "near campus" in mail.text, mail

    real_file = accounts.ACCOUNTS_FILE
    accounts.ACCOUNTS_FILE = Path(tempfile.mkdtemp()) / "accounts.json"
    sent: list[dict] = []
    real_call = phone.call
    try:
        assert "isn't approved" in str(_raises(lambda: phone.call("+14105550000", "hi")))  # empty allowlist
        accounts.save({"twilio": {"sid": "ACtest", "token": accounts.protect("tok"), "from": "+14105550000"},
                       "me": "+14105551111", "contacts": {"mom": "+14105552222"}})

        def fake_twilio(request: httpx.Request) -> httpx.Response:
            sent.append({"url": str(request.url), "body": request.content.decode(),
                         "auth": request.headers["authorization"]})
            return httpx.Response(201, json={"sid": "CA123"})

        assert real_call("+14105551111", "hi", httpx.Client(transport=httpx.MockTransport(fake_twilio))) == "CA123"
        assert "/Accounts/ACtest/Calls.json" in sent[0]["url"] and "To=%2B14105551111" in sent[0]["body"]
        assert "isn't approved" in str(_raises(lambda: real_call("+19995550000", "hi")))
        assert "isn't on your approved contacts" in agent.respond("Call Bob and tell him hello")

        calls: list[tuple[str, str]] = []
        phone.call = lambda number, message, client=None: calls.append((number, message)) or "CA1"
        reply = agent.respond("Call mom and tell her I'll be late")
        assert reply.startswith("Shall I call Mom") and not calls, reply
        assert agent.respond("yes") == "Calling Mom now." and calls[-1][0] == "+14105552222"
        assert "AI assistant" in calls[-1][1]
        agent.respond("Call mom")
        assert agent.respond("no") == "Very well, I won't call." and len(calls) == 1

        done = threading.Event()
        agent.check_email = lambda topic, sender="": f"Two new listings about {topic}."
        phone.call = lambda number, message, client=None: (calls.append((number, message)), done.set())
        reply = agent.respond("Check my email for new listings and call me back when you're done")
        assert reply.startswith("Right away") and done.wait(10), reply
        assert calls[-1] == ("+14105551111", f"Hello {agent.memory.address}, it's Jarvis. Two new listings about listings.")
        del agent.check_email
        assert "Gmail isn't connected" in agent.respond("Check my email for listings")
        assert json.loads(accounts.ACCOUNTS_FILE.read_text())["twilio"]["token"] != "tok"  # stored encrypted
    finally:
        phone.call = real_call
        accounts.ACCOUNTS_FILE = real_file
    print("PASS  email and calls (parsing, encryption, Twilio request, approvals, call back)")


def _raises(fn) -> Exception | None:
    try:
        fn()
    except Exception as e:
        return e
    return None


def check_memory(agent: JarvisDesktop) -> bool:
    """Memory commands and onboarding on a throwaway file, then one real chat that must use it."""
    import tempfile

    p = memory.parse
    assert p("Hey Jarvis, remember that my chem exam is on Friday.") == ("remember", "My chem exam is on Friday")
    assert p("Please forget about the chem exam") == ("forget", "the chem exam")
    assert p("Can you get to know me?") == ("onboard", "")
    for q in ["Do you remember what I said?", "Open Chrome", "What's my name?"]:
        assert p(q) is None, q

    real, real_about_me = agent.memory, memory.about_me
    agent.memory = memory.Memory(Path(tempfile.mkdtemp()) / "memory.json")
    try:
        assert agent.memory.needs_onboarding and agent.memory.address == "sir"
        answers = iter(["My name is Alex Rivera.", "Call me Alex.", "skip", "stop"])
        agent.ask = lambda _q: next(answers)
        agent.speak = lambda _t: None
        agent.get_to_know(only_missing=True)
        again = memory.Memory(agent.memory.path)  # reload from disk
        assert again.profile["name"] == "My name is Alex Rivera." and "school" not in again.profile
        assert again.address == "Alex" and not again.needs_onboarding
        assert agent.respond("Remember that my chem exam is on Friday.").startswith("Noted, Alex")
        assert "chem exam" in agent.memory.context()
        assert "forgotten 1 note" in agent.respond("Forget about the chem exam.")
        about = agent.memory.path.with_name("about-me.txt")
        about.write_text("# a comment\nI play bass.\n", encoding="utf-8")
        assert memory.about_me(about) == "I play bass." and memory.about_me(about.with_name("none.txt")) == ""
        memory.about_me = lambda *_: ""  # the user's real file would answer for the made-up one
        agent.respond("Remember that my favorite food is jollof rice.")
        t = time.time()
        reply = agent.chat("What's my name, and what's my favorite food?")
        ok = "alex" in reply.lower() and "jollof" in reply.lower()
        print(f"{'PASS' if ok else 'FAIL'}  memory in chat {time.time() - t:.0f}s: {reply!r}")
        return ok
    finally:
        agent.memory, memory.about_me = real, real_about_me
        del agent.ask, agent.speak  # back to the real methods


def main() -> int:
    assert for_speech("**Hi** `there`") == "Hi there"
    assert sentences("Yes. It is 3.5 miles away. Shall I open the map for you?") == [
        "Yes. It is 3.5 miles away.", "Shall I open the map for you?"]
    for heard, want in {"Hey Jarvis, open YouTube.": "open YouTube.", "Hey Travis why is it hot?": "why is it hot?",
                        "Jarvis, stop": "stop", "Hey, Jarvis.": "", "Open Jarvis": "Open Jarvis"}.items():
        assert without_wake_phrase(heard) == want, (heard, without_wake_phrase(heard))
    assert sentences("") == [] and sentences("No full stop") == ["No full stop"]
    check_speaking()
    for q in ["What's on my screen?", "whats this", "What does this error mean?", "Read this for me"]:
        assert wants_screen(q), q
    for q in ["What is the capital of France?", "Tell me a joke", "What is two plus two?"]:
        assert not wants_screen(q), q
    check_actions()
    # Test on the local model without touching the user's own choice.
    models.CHOICE_FILE = Path(tempfile.mkdtemp()) / "jarvis-model.txt"
    agent = JarvisDesktop(
        "http://127.0.0.1:8000", KEY_FILE.read_text().strip(), "qwen3-vl:4b-instruct", "bm_george", 0.5
    )

    def say(text: str, voice: str) -> bytes:
        r = agent.http.post("/v1/speech/synthesize", json={"text": text, "voice_id": voice})
        r.raise_for_status()
        return r.content

    ok = True
    for text, voice, should_wake in [
        ("Hey Jarvis.", "am_michael", True),
        ("Hey Jarvis.", "bf_emma", True),
        ("Hey Marvin, how is it going?", "am_michael", False),
        ("The weather is nice today.", "bf_emma", False),
    ]:
        score = peak_score(agent, to_16k_int16(say(text, voice)))
        woke = score >= agent.threshold
        ok &= woke == should_wake
        print(f"{'PASS' if woke == should_wake else 'FAIL'}  {score:.2f}  {voice:10} {text!r}")

    question = say("What is two plus two?", "am_michael")
    text = agent.transcribe(question)
    reply = agent.chat(text)
    print(f"heard: {text!r}\nreply: {reply!r}")
    ok &= bool(reply.strip())
    agent.history = []
    check_email_and_calls(agent)
    check_laptop_questions(agent)
    check_models(agent)
    check_display(agent)
    check_window_control(agent)
    ok &= check_voice(agent, say)
    ok &= check_memory(agent)
    if "--window" in sys.argv:
        ok &= check_window_live()
    if "--vision" in sys.argv:
        ok &= check_vision(agent)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
