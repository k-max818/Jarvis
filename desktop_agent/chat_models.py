"""The four models Jarvis can chat with, and which one is on.

Say or type "switch to Claude", "switch to Nvidia", "switch to Lightning",
"switch to local" or "next model". The choice is saved in one file, so the
laptop and the phone always use the same model. API keys are read from
%USERPROFILE%\\.openjarvis\\cloud-keys.env on every question, so a new key works
without a restart. The local model needs no key and is the fallback.
"""

from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass
from pathlib import Path

import httpx

from actions import _POLITE, normalize

KEYS_FILE = Path.home() / ".openjarvis" / "cloud-keys.env"
CHOICE_FILE = Path.home() / ".openjarvis" / "jarvis-model.txt"
NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
TIMEOUT_S = 60


@dataclass(frozen=True)
class Model:
    key: str
    label: str
    id: str  # empty for local: Brain already knows which Ollama model to use
    env: str  # the API key it needs
    personal: bool  # may see Jarvis's notes about the user
    about: str  # shown in the display
    names: tuple[str, ...]  # what people say, plus common mishearings


MODELS = [
    Model("local", "Local Qwen3-VL", "", "", True, "On this laptop · private · free",
          ("local", "ollama", "olamo", "olama", "qwen", "offline", "laptop")),
    Model("claude", "Claude Opus 5.6", "claude-opus-5-6", "ANTHROPIC_API_KEY", True, "Smartest · paid per use",
          ("claude", "cloud", "claude opus", "opus", "opus 5.6", "claude opus 5.6", "anthropic")),
    # NVIDIA's free trial terms forbid sending personal data and let NVIDIA train on what is sent.
    Model("nvidia", "Nemotron Super", "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_API_KEY", False, "NVIDIA free trial · no private data",
          ("nvidia", "nemotron", "nemotron super", "nvidia super", "super")),
    Model("lightning", "Nemotron Lightning", "nvidia/nemotron-3.5-lightning-30b-a3b", "NVIDIA_API_KEY", False, "NVIDIA free trial · fastest",
          ("lightning", "nemotron lightning", "nvidia lightning", "fast")),
]
LOCAL = MODELS[0]
_BY_NAME = {n: m for m in MODELS for n in m.names}
# Said alone, these are ordinary words rather than a choice of model.
_ORDINARY = {"local", "offline", "laptop", "cloud", "super", "fast"}

_THING = r"(?:(?:the|your|my) )?(?:ai )?(?:models?|brain|ai)"
_SWITCH = re.compile(_POLITE + r"(?:switch|change|swap)(?: " + _THING + r")?(?: back| over)? to (?:the )?(.+?)(?: (?:model|ai|brain))?$")
_USE = re.compile(_POLITE + r"use (?:the )?(.+?)(?: (?:model|ai|brain))?$")
_NEXT = re.compile(_POLITE + r"(?:(?:(?:switch|change|swap|use) (?:to )?)?(?:the )?next model|(?:switch|change|swap) " + _THING + r")$")
_WHICH = re.compile(
    _POLITE + r"(?:(?:what|which) (?:ai )?models? (?:are you|do you have|can (?:you|i) use|is (?:on|active|running))\b.*"
    r"|list (?:the |your )?models)$"
)


class ModelError(Exception):
    """A cloud model could not answer; the message is short enough to say out loud."""


def api_key(name: str, path: Path | None = None) -> str:
    path = path or KEYS_FILE
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == name and (v := v.strip().strip("\"'")):
                return v
    return os.environ.get(name, "")


def ready(m: Model) -> bool:
    return not m.env or bool(api_key(m.env))


def current() -> Model:
    key = CHOICE_FILE.read_text(encoding="utf-8").strip() if CHOICE_FILE.exists() else ""
    return next((m for m in MODELS if m.key == key), LOCAL)


def named(spoken: str) -> Model | None:
    spoken = spoken.strip(" ,.'")
    close = difflib.get_close_matches(spoken, _BY_NAME, n=1, cutoff=0.8)
    return _BY_NAME[close[0]] if close else None


def parse(text: str) -> tuple[str, Model | None] | None:
    """('switch', model) | ('next', None) | ('which', None) | None for anything else."""
    t = normalize(text).rstrip(" ,")
    if _WHICH.match(t):
        return ("which", None)
    if _NEXT.match(t):
        return ("next", None)
    if (m := _SWITCH.match(t) or _USE.match(t)) and (model := named(m.group(1))):
        return ("switch", model)
    # Speech-to-text mangles the start ("So I switch to an Emotron Lightning"), so look at the end too.
    if (m := re.search(r"\bswitch to (?:an? |the )?(.+)$", t)) and (model := named(m.group(1))):
        return ("switch", model)
    if t in _BY_NAME and t not in _ORDINARY:  # just "Lightning", after hearing the list
        return ("switch", _BY_NAME[t])
    return None


def switch(m: Model) -> str:
    if not ready(m):
        return f"{m.label} needs a key first. Add {m.env} to cloud-keys.env in your .openjarvis folder."
    CHOICE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CHOICE_FILE.write_text(m.key, encoding="utf-8")
    return f"Switched to {m.label}." + ("" if m.personal else " I won't share my notes about you with it.")


def run(cmd: tuple[str, Model | None]) -> str:
    kind, model = cmd
    now = current()
    if kind == "switch":
        return switch(model)
    if kind == "next":
        i = MODELS.index(now)
        following = next((m for m in MODELS[i + 1:] + MODELS[:i] if ready(m)), None)
        return switch(following) if following else "Only the local model is set up. Add keys to cloud-keys.env for the others."
    *some, last = [m.label + ("" if ready(m) else " (needs a key)") for m in MODELS if m is not now]
    return f"I'm on {now.label} right now. I can also switch to {', '.join(some)} or {last}."


def ask(m: Model, system: str, messages: list[dict]) -> str:
    """One answer from a cloud model, or ModelError."""
    if not (key := api_key(m.env)):
        raise ModelError("its key is missing")
    reply = _ask_claude(m, key, system, messages) if m.key == "claude" else _ask_nvidia(m, key, system, messages)
    if not reply:
        raise ModelError("it sent an empty answer")
    return reply


def _ask_claude(m: Model, key: str, system: str, messages: list[dict]) -> str:
    try:
        import anthropic
    except ImportError:
        raise ModelError("the anthropic package is not installed") from None
    try:
        r = anthropic.Anthropic(api_key=key, timeout=TIMEOUT_S, max_retries=1).beta.messages.create(
            model=m.id,
            max_tokens=4096,  # includes thinking, which Opus 5.6 always does
            output_config={"effort": "low"},  # quick spoken answers
            system=system,
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # another Claude answers if the safety filter wrongly declines
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        raise ModelError("its key was rejected") from None
    except anthropic.RateLimitError:
        raise ModelError("it hit its usage limit") from None
    except anthropic.APIStatusError as e:
        print(f"  claude error: {e.status_code} {e.message}", flush=True)
        raise ModelError("the account is out of credit" if "credit balance" in str(e.message)
                         else f"it returned error {e.status_code}") from None
    except anthropic.APIConnectionError:
        raise ModelError("I can't connect to it") from None
    if r.stop_reason == "refusal":
        raise ModelError("it declined that question")
    return "".join(b.text for b in r.content if b.type == "text").strip()


def _ask_nvidia(m: Model, key: str, system: str, messages: list[dict]) -> str:
    try:
        r = httpx.post(
            NVIDIA_URL,
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": m.id,
                "messages": [{"role": "system", "content": system}, *messages],
                "max_tokens": 2048,
                "stream": False,
                "chat_template_kwargs": {"enable_thinking": False},
            },
            timeout=TIMEOUT_S,
        )
    except httpx.HTTPError:
        raise ModelError("I can't connect to it") from None
    if r.status_code in (401, 403):
        raise ModelError("its key was rejected")
    if r.status_code in (402, 429):
        raise ModelError("it hit its free limit")
    if r.status_code != 200:
        print(f"  nvidia error: {r.status_code} {r.text[:300]}", flush=True)
        raise ModelError(f"it returned error {r.status_code}")
    text = r.json()["choices"][0]["message"].get("content") or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
