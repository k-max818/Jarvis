"""Self-test for Jarvis Desktop without a microphone.

Kokoro (via the running Jarvis server) speaks a few phrases; each is fed through
the wake word detector, and one full request goes through transcribe -> chat.
Needs the Jarvis server running.

    .venv\\Scripts\\python.exe desktop_agent\\selftest.py
"""

from __future__ import annotations

import io
import sys

import numpy as np
import soundfile as sf
from scipy.signal import resample_poly

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
from jarvis_desktop import CHUNK, KEY_FILE, WAKE_MODEL, JarvisDesktop, for_speech  # noqa: E402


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


def main() -> int:
    assert for_speech("**Hi** `there`") == "Hi there"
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
    print("ALL PASS" if ok else "SOME FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
