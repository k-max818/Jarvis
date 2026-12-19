"""Self-test for Jarvis Desktop without a microphone.

Kokoro (via the running Jarvis server) speaks a few phrases; each is fed through
the wake word detector, and one full request goes through transcribe -> chat.
Needs the Jarvis server running. --vision also checks screen reading (slow on CPU).

    .venv\\Scripts\\python.exe desktop_agent\\selftest.py
    .venv\\Scripts\\python.exe desktop_agent\\selftest.py --vision
"""

from __future__ import annotations

import base64
import io
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
import actions  # noqa: E402
import memory  # noqa: E402
from jarvis_desktop import (  # noqa: E402
    CHUNK,
    KEY_FILE,
    WAKE_MODEL,
    JarvisDesktop,
    for_speech,
    wants_screen,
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
    assert all(actions.inside_user_folders(r) for r in actions.user_roots())
    assert not actions.inside_user_folders(actions.Path("C:/Windows/System32/cmd.exe"))
    print("PASS  laptop actions (parsing, app matching, safety)")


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

    real = agent.memory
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
        agent.respond("Remember that my favorite food is jollof rice.")
        t = time.time()
        reply = agent.chat("What's my name, and what's my favorite food?")
        ok = "alex" in reply.lower() and "jollof" in reply.lower()
        print(f"{'PASS' if ok else 'FAIL'}  memory in chat {time.time() - t:.0f}s: {reply!r}")
        return ok
    finally:
        agent.memory = real
        del agent.ask, agent.speak  # back to the real methods


def main() -> int:
    assert for_speech("**Hi** `there`") == "Hi there"
    for q in ["What's on my screen?", "whats this", "What does this error mean?", "Read this for me"]:
        assert wants_screen(q), q
    for q in ["What is the capital of France?", "Tell me a joke", "What is two plus two?"]:
        assert not wants_screen(q), q
    check_actions()
    agent = JarvisDesktop(
        "http://127.0.0.1:8000", KEY_FILE.read_text().strip(), "qwen3.5:2b", "bm_george", 0.5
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
    ok &= check_memory(agent)
    if "--vision" in sys.argv:
        ok &= check_vision(agent)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
