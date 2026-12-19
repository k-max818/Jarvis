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
    ok &= check_memory(agent)
    if "--vision" in sys.argv:
        ok &= check_vision(agent)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
