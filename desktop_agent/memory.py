"""Long-term memory for Jarvis Desktop: who the user is, and facts they asked Jarvis to keep.

Stored only on this laptop, in %USERPROFILE%\\.openjarvis\\jarvis-memory.json
(never in the repository). The file is plain JSON, so it can be read or edited
by hand; deleting it makes Jarvis start over with the get-to-know-you questions.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

from actions import _POLITE, normalize

MEMORY_FILE = Path.home() / ".openjarvis" / "jarvis-memory.json"
MAX_FACTS_IN_PROMPT = 40  # keeps the prompt small enough for the 2B model
ABOUT_ME_FILE = Path.home() / ".openjarvis" / "about-me.txt"  # written by hand, read on every answer
MAX_ABOUT_ME_CHARS = 4000

QUESTIONS = [
    ("name", "What's your name?"),
    ("call_me", "What would you like me to call you? Sir, your first name, or something else?"),
    ("school", "Where do you go to school, and what are you studying?"),
    ("week", "What does a normal week look like for you? Classes, work, anything regular."),
    ("interests", "What are you into outside of class?"),
    ("goals", "What are you working toward right now?"),
    ("style", "How do you like your answers? Short and to the point, or more detail?"),
    ("other", "Is there anything else you'd like me to always remember about you?"),
]
LABELS = {
    "name": "Name", "call_me": "Call them", "school": "School and studies", "week": "Typical week",
    "interests": "Interests", "goals": "Current goals", "style": "Prefers answers", "other": "Also",
}

_REMEMBER = re.compile(_POLITE + r"(?:please )?(?:remember|don't forget|make a note|note)\b")
_REMEMBER_TEXT = re.compile(r"\b(?:remember|don'?t forget|make a note|note)\b(?: (?:that|this))?[,:]?\s+(.+)$", re.I | re.S)
_FORGET = re.compile(_POLITE + r"(?:please )?forget (?:that |about |what i said about )?(.+)$")
_ONBOARD = re.compile(r"\b(get to know me|ask me (?:your|the|some|those) questions|interview me|ask me about myself)\b")
_STOPWORDS = {"the", "a", "an", "my", "i", "that", "about", "is", "are", "to", "of", "me"}


def parse(text: str) -> tuple[str, str] | None:
    """('remember', fact) | ('forget', topic) | ('onboard', '') | None."""
    t = normalize(text)
    if _ONBOARD.search(t):
        return ("onboard", "")
    if _REMEMBER.match(t) and (m := _REMEMBER_TEXT.search(text.strip())):
        fact = m.group(1).strip().rstrip(".!?")
        return ("remember", fact[0].upper() + fact[1:]) if fact else None
    if m := _FORGET.match(t):
        topic = m.group(1).strip()
        return ("forget", topic) if topic else None
    return None


class Memory:
    def __init__(self, path: Path = MEMORY_FILE) -> None:
        self.path = path
        self.profile: dict[str, str] = {}
        self.facts: list[dict[str, str]] = []
        self.load()

    def load(self) -> None:
        """Re-read the file: Jarvis Desktop and the server (phone) both write it."""
        data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.profile = data.get("profile", {})
        self.facts = data.get("facts", [])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"profile": self.profile, "facts": self.facts}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)  # never leaves a half-written file

    # -- get to know you ---------------------------------------------------
    @property
    def needs_onboarding(self) -> bool:
        self.load()
        return "_onboarded" not in self.profile

    def set_answer(self, key: str, answer: str) -> None:
        self.load()
        self.profile[key] = answer.strip()
        self.save()

    def finish_onboarding(self) -> None:
        self.load()
        self.profile["_onboarded"] = date.today().isoformat()
        self.save()

    @property
    def address(self) -> str:
        """How Jarvis addresses the user; 'sir' until told otherwise."""
        call = self.profile.get("call_me", "").strip().rstrip(".")
        call = re.sub(r"^(?:you can )?(?:just )?(?:call me|i'?d like|i would like)\s+", "", call, flags=re.I)
        return call if 0 < len(call) <= 30 else "sir"

    # -- facts -------------------------------------------------------------
    def remember(self, fact: str) -> None:
        self.load()
        self.facts.append({"text": fact, "added": date.today().isoformat()})
        self.save()

    def forget(self, topic: str) -> list[str]:
        """Remove facts mentioning every key word of the topic; return what was removed."""
        self.load()
        words = [w for w in normalize(topic).split() if w not in _STOPWORDS] or normalize(topic).split()
        gone = [f for f in self.facts if all(w in normalize(f["text"]) for w in words)]
        if gone:
            self.facts = [f for f in self.facts if f not in gone]
            self.save()
        return [f["text"] for f in gone]

    def context(self) -> str:
        """What Jarvis knows about the user, for the system prompt."""
        self.load()
        lines = [f"{LABELS[k]}: {v}" for k, v in self.profile.items() if k in LABELS and v]
        lines += [f"Noted {f['added']}: {f['text']}" for f in self.facts[-MAX_FACTS_IN_PROMPT:]]
        if about := about_me():
            lines.append(f"In their own words:\n{about}")
        return "\n".join(lines)


def about_me(path: Path = ABOUT_ME_FILE) -> str:
    """The user's hand-written notes about themselves; lines starting with # are skipped."""
    if not path.exists():
        return ""
    text = "\n".join(l for l in path.read_text(encoding="utf-8-sig").splitlines() if not l.lstrip().startswith("#"))
    # shortcut: cut at MAX_ABOUT_ME_CHARS so the 2B model stays accurate; raise it with a bigger model.
    return text.strip()[:MAX_ABOUT_ME_CHARS]
