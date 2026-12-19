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

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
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


def main() -> int:
    assert for_speech("**Hi** `there`") == "Hi there"
    for q in ["What's on my screen?", "whats this", "What does this error mean?", "Read this for me"]:
        assert wants_screen(q), q
    for q in ["What is the capital of France?", "Tell me a joke", "What is two plus two?"]:
        assert not wants_screen(q), q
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
    if "--vision" in sys.argv:
        ok &= check_vision(agent)
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
