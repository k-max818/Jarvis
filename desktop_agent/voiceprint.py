"""Speaker recognition: Jarvis Desktop answers only the voice that taught him.

"Hey Jarvis, learn my voice" records a few sentences and saves a voiceprint:
an average of 256 numbers per sentence from the WeSpeaker ResNet34 model
(CC-BY-4.0, https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM).
No audio is kept. The voiceprint stays on this laptop in
%USERPROFILE%\\.openjarvis\\voiceprint.json, never in the repository.

It is a filter, not a lock: a recording of the user or a very similar voice
can pass. The phone is not affected (it is protected by the API key).
"""

from __future__ import annotations

import io
import json
import re
from datetime import date
from pathlib import Path

import numpy as np

MODEL_FILE = Path.home() / ".openjarvis" / "models" / "voxceleb_resnet34_LM.onnx"
MODEL_URL = "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx"
MODEL_ID = "wespeaker-voxceleb-resnet34-LM"
VOICEPRINT_FILE = Path.home() / ".openjarvis" / "voiceprint.json"
# Cosine similarity needed to count as the user. Set from Kokoro voices in the
# selftest; tune with -VoiceThreshold once enrolled on the real voice and mic.
DEFAULT_THRESHOLD = 0.5
SAMPLE_RATE = 16000
MIN_SECONDS = 0.8  # shorter clips give unreliable scores

ENROLL_SENTENCES = [
    "Hey Jarvis, what's on my calendar for tomorrow morning?",
    "The quick brown fox jumps over the lazy dog near the river bank.",
    "Please open my downloads folder and find last week's chemistry notes.",
    "I usually grab coffee before my first class, then head to the library.",
]

_session = None
_LEARN = re.compile(r"\b(?:learn|remember|recognize|memorize|record|save) my voice\b")
_FORGET = re.compile(r"\b(?:forget|delete|erase|reset|stop recognizing) my voice\b")


def parse_command(text: str) -> str | None:
    """'learn' | 'forget' | None."""
    t = text.lower()
    return "forget" if _FORGET.search(t) else "learn" if _LEARN.search(t) else None


def wav_to_pcm(wav: bytes) -> np.ndarray:
    """WAV bytes (any rate) -> float32 mono at 16 kHz."""
    import soundfile as sf
    from scipy.signal import resample_poly

    data, sr = sf.read(io.BytesIO(wav), dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    return resample_poly(data, SAMPLE_RATE, sr).astype(np.float32) if sr != SAMPLE_RATE else data


def features(pcm: np.ndarray) -> np.ndarray:
    """80 log-mel filterbanks per 10 ms, mean-normalized: what WeSpeaker was trained on."""
    import kaldi_native_fbank as knf

    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0
    opts.frame_opts.samp_freq = SAMPLE_RATE
    opts.mel_opts.num_bins = 80
    fbank = knf.OnlineFbank(opts)
    fbank.accept_waveform(SAMPLE_RATE, (pcm * 32768).tolist())  # trained on 16-bit sample values
    fbank.input_finished()
    feats = np.array([fbank.get_frame(i) for i in range(fbank.num_frames_ready)], dtype=np.float32)
    return feats - feats.mean(axis=0)


def embed(pcm: np.ndarray) -> np.ndarray:
    """Unit-length voice embedding of a clip."""
    global _session
    if len(pcm) < MIN_SECONDS * SAMPLE_RATE:
        raise ValueError("clip too short to recognize a voice")
    if _session is None:
        import onnxruntime

        if not MODEL_FILE.exists():
            raise FileNotFoundError(f"voice model missing: download {MODEL_URL} to {MODEL_FILE}")
        _session = onnxruntime.InferenceSession(str(MODEL_FILE), providers=["CPUExecutionProvider"])
    e = _session.run(None, {"feats": features(pcm)[None]})[0][0]
    return e / np.linalg.norm(e)


class Voiceprint:
    def __init__(self, path: Path = VOICEPRINT_FILE, threshold: float = DEFAULT_THRESHOLD) -> None:
        self.path = path
        self.threshold = threshold
        self.vector: np.ndarray | None = None
        if path.exists():
            self.vector = np.array(json.loads(path.read_text(encoding="utf-8"))["embedding"], dtype=np.float32)

    @property
    def enrolled(self) -> bool:
        return self.vector is not None

    def score(self, pcm: np.ndarray) -> float:
        return float(embed(pcm) @ self.vector)

    def matches(self, pcm: np.ndarray) -> tuple[bool, float]:
        """(is it the user, score). Everyone matches until a voice is enrolled."""
        if not self.enrolled:
            return True, 1.0
        s = self.score(pcm)
        return s >= self.threshold, s

    def enroll(self, clips: list[np.ndarray]) -> None:
        mean = np.mean([embed(c) for c in clips], axis=0)
        self.vector = (mean / np.linalg.norm(mean)).astype(np.float32)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"model": MODEL_ID, "added": date.today().isoformat(),
                                   "embedding": [round(float(x), 6) for x in self.vector]}), encoding="utf-8")
        tmp.replace(self.path)
