"""Phase 3 laptop actions for Jarvis Desktop: open, find, summarize. Read-only.

Requests are matched in code, never by the language model, so Jarvis only says
it did something after it really did. Safety rules:

* No shell. Apps open only from Start menu shortcuts (plus a few built-in
  Windows apps), through ``os.startfile``. Terminals, admin tools and
  uninstallers are refused.
* Files are searched and opened only inside the user's own folders (Desktop,
  Documents, Downloads, Pictures, Music, Videos, OneDrive), and only document
  or media types are opened, never programs or scripts.
* Nothing is changed, moved or deleted.
"""

from __future__ import annotations

import ctypes
import difflib
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# -- parsing -----------------------------------------------------------------
_POLITE = r"^(?:(?:hey )?jarvis,? |ok,? |okay,? |so,? |um,? |uh,? )*(?:(?:can|could|would|will) you,? |please,? |i want you to )*"
_OPEN = re.compile(_POLITE + r"(?:please )?(?:open|launch|start|go to|pull up|bring up)(?: up)? (.+)$")
_FIND = re.compile(
    _POLITE + r"(?:please )?(?:find|search for|look for|locate)"
    r"(?: (?:my|the|a|an|all|any))?(?: (?:files?|documents?|docs?))?(?: (?:called|named|about|with))? (.+)$"
)
_SUMMARIZE = re.compile(_POLITE + r"(?:please )?(?:summari[sz]e|sum up|give me a summary of|tl ?dr)(?: of)? (.+)$")
_CLIPBOARD = re.compile(r"\b(clipboard|what i copied|what i just copied|copied text)\b")
_SPLIT = re.compile(r"\s*(?:,|\band then\b|\bthen\b|\band\b|&)\s*")
_LEAD = re.compile(r"^(?:up |the |my |a |an |me )+")
_TRAIL = re.compile(r"(?: (?:for me|please|now|right now|app|application|program))+$")
_DEICTIC = re.compile(r"^(?:this|that|it|these|those|what|here)\b")  # "summarize this" is about the screen
_FILE_WORDS = re.compile(r"^(?:(?:the|my|a|an) )?(?:(?:file|document|doc|pdf)s? )?(?:(?:called|named) )?")


@dataclass
class Intent:
    kind: str  # "open" | "find" | "summarize_clipboard" | "summarize_file"
    targets: list[str]


def normalize(text: str) -> str:
    """Whisper output -> lowercase words; keeps dots inside names like github.com."""
    text = text.lower().replace("\u2019", "'")
    text = re.sub(r"[^a-z0-9'.,\- ]+", " ", text)  # commas kept: they separate targets
    text = re.sub(r"\.(?=\s|$)", " ", text)  # sentence dots, not github.com
    return re.sub(r"\s+", " ", text).strip()


def _clean(target: str) -> str:
    target = _TRAIL.sub("", _LEAD.sub("", target.strip()))
    return target.strip(" ',-")


def parse(text: str) -> Intent | None:
    """Return the action the user asked for, or None for an ordinary question."""
    intent = _parse(normalize(text))
    if intent and any(_DEICTIC.match(t) for t in intent.targets):
        return None
    return intent


def _parse(t: str) -> Intent | None:
    if m := _SUMMARIZE.match(t):
        rest = m.group(1)
        if _CLIPBOARD.search(rest):
            return Intent("summarize_clipboard", [])
        name = _clean(_FILE_WORDS.sub("", rest))
        return Intent("summarize_file", [name]) if name else None
    if m := _FIND.match(t):
        name = _clean(_FILE_WORDS.sub("", m.group(1)))
        return Intent("find", [name]) if name else None
    if m := _OPEN.match(t):
        targets = [_clean(p) for p in _SPLIT.split(m.group(1))]
        targets = [p for p in targets if p]
        return Intent("open", targets) if targets else None
    return None


# -- user folders ------------------------------------------------------------
_KNOWN = {
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
}
_FOLDER_ALIASES = {"photos": "pictures", "download": "downloads", "docs": "documents", "video": "videos"}


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


def known_folder(name: str) -> Path | None:
    """Real path of a user folder; Documents and Desktop are often moved into OneDrive."""
    guid = _GUID.from_buffer_copy(uuid.UUID(_KNOWN[name]).bytes_le)
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
        return None
    try:
        return Path(out.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def user_roots() -> list[Path]:
    """The only folders Jarvis may search or open files in."""
    roots = [p for n in _KNOWN if (p := known_folder(n)) and p.is_dir()]
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if (d := os.environ.get(var)) and Path(d).is_dir():
            roots.append(Path(d))
    roots = sorted({r.resolve() for r in roots}, key=lambda p: len(p.parts))
    return [r for i, r in enumerate(roots) if not any(r.is_relative_to(o) for o in roots[:i])]


def inside_user_folders(path: Path) -> bool:
    p = path.resolve()
    return any(p.is_relative_to(r) for r in user_roots())


# -- apps --------------------------------------------------------------------
_START_MENUS = [
    Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
    Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
]
_BLOCKED_APPS = re.compile(
    r"uninstall|command prompt|powershell|developer|native tools|cross tools|registry|^run$|services|"
    r"computer management|task scheduler|firewall|recoverydrive|disk cleanup|git bash|git cmd|^wsl|"
    r"system configuration|event viewer|component services|odbc|iscsi|administrative|"
    r"memory diagnostics|terminal|cmd",
    re.I,
)
# shortcut: Store apps (Notepad, Calculator, Settings) have no Start menu .lnk; add others as needed.
_BUILTIN_APPS = {
    "notepad": ("Notepad", "notepad.exe"),
    "calculator": ("Calculator", "calc.exe"),
    "calc": ("Calculator", "calc.exe"),
    "settings": ("Settings", "ms-settings:"),
    "paint": ("Paint", "mspaint.exe"),
    "snipping tool": ("Snipping Tool", "ms-screenclip:"),
    "explorer": ("File Explorer", "explorer.exe"),
}
_APP_ALIASES = {"vs code": "visual studio code", "vscode": "visual studio code", "edge": "microsoft edge",
                "outlook": "outlook (classic)", "powerpoint": "powerpoint", "chrome": "google chrome"}
_SITES = {"google": "https://www.google.com", "gmail": "https://mail.google.com", "github": "https://github.com",
          "chatgpt": "https://chatgpt.com", "reddit": "https://www.reddit.com", "netflix": "https://www.netflix.com"}
_DOMAIN = re.compile(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:/\S*)?$")


def start_menu_apps() -> dict[str, Path]:
    apps: dict[str, Path] = {}
    for root in _START_MENUS:
        if root.is_dir():
            for lnk in root.rglob("*.lnk"):
                apps.setdefault(lnk.stem.lower(), lnk)
    return apps


def find_app(name: str, apps: dict[str, Path]) -> tuple[str, Path] | None:
    """Best Start menu match: exact name, then whole words, then a long-enough substring."""
    name = _APP_ALIASES.get(name, name)
    words = name.split()
    ranked = []
    for key in apps:
        if key == name:
            rank = 0
        elif all(w in key.split() for w in words):
            rank = 1
        elif len(name) >= 4 and name in key:
            rank = 2
        else:
            continue
        ranked.append((rank, len(key), key))
    if not ranked:
        return None
    key = min(ranked)[2]
    return key, apps[key]


def sounds_like_app(name: str, apps: dict[str, Path]) -> tuple[str, Path] | None:
    """Closest-spelled Start menu app, for names speech-to-text misheard ("olamo" -> Ollama)."""
    squashed = {k.replace(" ", ""): k for k in apps}
    close = difflib.get_close_matches(name.replace(" ", ""), list(squashed), n=1, cutoff=0.7)
    return (squashed[close[0]], apps[squashed[close[0]]]) if close else None


# -- files -------------------------------------------------------------------
OPENABLE = {".txt", ".md", ".pdf", ".doc", ".docx", ".rtf", ".odt", ".xls", ".xlsx", ".csv", ".ppt", ".pptx",
            ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".mp3", ".wav", ".m4a", ".mp4", ".mov", ".mkv",
            ".json", ".log"}
READABLE = {".txt", ".md", ".csv", ".log", ".json", ".docx", ".pdf", ".rtf"}
_SKIP_DIRS = {"node_modules", "appdata", "__pycache__", "site-packages", "venv", ".venv", "$recycle.bin"}
_FILLER = {"the", "my", "a", "an", "file", "files", "document", "documents", "doc", "called", "named", "about"}


def find_files(query: str, exts: set[str] | None = None, limit: int = 5,
               max_files: int = 60000, max_seconds: float = 6.0) -> list[Path]:
    """Names only (contents are never read, so OneDrive cloud files stay in the cloud). Newest first."""
    words = [w for w in re.split(r"[\s_.-]+", query.lower()) if w and w not in _FILLER]
    if not words:
        return []
    want_ext = next((("." + w) for w in words if "." + w in OPENABLE), None)
    if want_ext:  # "resume pdf" -> name has "resume", extension .pdf
        words = [w for w in words if "." + w != want_ext] or words
    hits: list[tuple[float, Path]] = []
    seen, deadline = 0, time.monotonic() + max_seconds
    for root in user_roots():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d.lower() not in _SKIP_DIRS]
            for f in filenames:
                seen += 1
                low = f.lower()
                ext = os.path.splitext(low)[1]
                if want_ext and ext != want_ext:
                    continue
                if exts and ext not in exts:
                    continue
                if all(w in low for w in words):
                    p = Path(dirpath, f)
                    try:
                        hits.append((p.stat().st_mtime, p))
                    except OSError:
                        pass
            if seen > max_files or time.monotonic() > deadline:
                break
    return [p for _, p in sorted(hits, reverse=True)[:limit]]


def read_text(path: Path, max_chars: int = 10000) -> str:
    ext = path.suffix.lower()
    if ext == ".docx":
        import docx

        text = "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    elif ext == ".pdf":
        import pdfplumber

        with pdfplumber.open(str(path)) as pdf:
            text = "\n".join((page.extract_text() or "") for page in pdf.pages[:15])
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars]


def clipboard_text() -> str:
    """Unicode text on the clipboard, read with Win32 calls (safe off the main thread)."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not user32.OpenClipboard(None):
        return ""
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        try:
            return ctypes.wstring_at(ptr) if ptr else ""
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def spoken_name(path: Path) -> str:
    return f"{path.stem} in {path.parent.name or 'your folder'}"


def join_words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


# -- doing it ----------------------------------------------------------------
def open_target(target: str, apps: dict[str, Path], startfile: Callable[[str], None]) -> str:
    """Open one thing; return what was opened, or raise LookupError with a spoken reason."""
    folder = target.removesuffix(" folder").strip()
    folder = _FOLDER_ALIASES.get(folder, folder)
    if folder in _KNOWN and (p := known_folder(folder)):
        startfile(str(p))
        return f"your {folder} folder"
    if target in _BUILTIN_APPS:
        label, cmd = _BUILTIN_APPS[target]
        startfile(cmd)
        return label
    if match := find_app(target, apps):
        key, lnk = match
        if _BLOCKED_APPS.search(key):
            raise LookupError(f"I won't open {lnk.stem} by voice, for safety")
        startfile(str(lnk))
        return lnk.stem
    if target in _SITES:
        startfile(_SITES[target])
        return target.capitalize()
    site = target.replace(" dot ", ".").replace(" ", "")
    if _DOMAIN.match(site):
        startfile("https://" + site)
        return site
    files = [p for p in find_files(target) if p.suffix.lower() in OPENABLE and inside_user_folders(p)]
    if files:
        print(f"  opening {files[0]}", flush=True)
        startfile(str(files[0]))
        return files[0].name
    if (match := sounds_like_app(target, apps)) and not _BLOCKED_APPS.search(match[0]):
        startfile(str(match[1]))
        return match[1].stem
    raise LookupError(f"I couldn't find an app, website or file called {target}")


def run(intent: Intent, summarize: Callable[[str, str], str],
        startfile: Callable[[str], None] = os.startfile) -> str:
    """Carry out the intent and return the spoken reply, built from what really happened."""
    if intent.kind == "open":
        apps = start_menu_apps()
        opened, problems = [], []
        for target in intent.targets:
            try:
                opened.append(open_target(target, apps, startfile))
            except LookupError as e:
                problems.append(str(e))
            except OSError as e:
                problems.append(f"Windows couldn't open {target}")
                print(f"  open failed: {target}: {e}", flush=True)
        parts = [f"Opening {join_words(opened)}."] if opened else []
        parts += [p + "." for p in problems]
        return " ".join(parts)

    if intent.kind == "find":
        files = find_files(intent.targets[0])
        for p in files:
            print(f"  found {p}", flush=True)
        if not files:
            return f"I couldn't find any files named {intent.targets[0]} in your folders."
        if len(files) == 1:
            return f"I found {files[0].name}, in {files[0].parent.name}."
        more = "at least " if len(files) >= 5 else ""
        return f"I found {more}{len(files)} files. The newest is {spoken_name(files[0])}."

    if intent.kind == "summarize_clipboard":
        text = clipboard_text().strip()
        if not text:
            return "Your clipboard doesn't have any text in it."
        return summarize(text[:10000], "the text on the clipboard")

    if intent.kind == "summarize_file":
        files = [p for p in find_files(intent.targets[0], exts=READABLE) if inside_user_folders(p)]
        if not files:
            return f"I couldn't find a text document named {intent.targets[0]} in your folders."
        print(f"  summarizing {files[0]}", flush=True)
        try:
            text = read_text(files[0]).strip()
        except Exception as e:  # corrupt or locked file: say so instead of crashing the listener
            print(f"  read failed: {e}", flush=True)
            return f"I found {files[0].name} but couldn't read it."
        if not text:
            return f"{files[0].name} has no text I can read."
        return summarize(text, files[0].name)

    return ""
