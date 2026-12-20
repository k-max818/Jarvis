"""Control one window by voice or from the phone: type, press keys, click by name, scroll.

Jarvis only ever touches the window that was in front when you spoke to him
(Jarvis Desktop notes it the moment it hears "Hey Jarvis"); other windows and
the other monitors are left alone. It uses Windows UI Automation and keyboard
input, never the mouse, so the pointer does not move.

Safety:
- terminals, PowerShell, admin tools, password managers and Windows Security are refused;
- it never types into a password box;
- clicks on buttons like Send, Delete, Buy or Sign out, and keys like Alt+F4,
  wait for a spoken "yes" first (see Brain.respond).
"""

from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes

from actions import _BLOCKED_APPS, _POLITE, normalize

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SendInput.argtypes = (wintypes.UINT, ctypes.c_void_p, ctypes.c_int)
user32.VkKeyScanW.restype = ctypes.c_short

MAX_TYPED_CHARS = 2000
_BLOCKED_PROCESSES = re.compile(
    r"^(cmd|powershell|pwsh|windowsterminal|wt|openconsole|conhost|bash|wsl|python|pythonw|"
    r"regedit|mmc|taskmgr|securityhealthhost|securityhealthsystray|1password|keepass\w*|bitwarden|"
    r"lastpass|dashlane|consent|credentialuibroker|logonui|lockapp)\.exe$",
    re.I,
)
# Anything that sends, spends, deletes, closes or signs in/out needs a yes first.
RISKY_NAMES = re.compile(
    r"\b(send|delete|remove|trash|discard|buy|purchase|pay|checkout|check out|order|submit|post|"
    r"publish|share|sign in|sign out|log in|log out|logout|login|transfer|uninstall|close|quit|exit|"
    r"confirm|accept|agree|allow|reply all|forward|unsubscribe|empty|format|reset|erase|install|"
    r"save|overwrite|replace)\b",
    re.I,
)

# -- parsing --------------------------------------------------------------------
_TYPE = re.compile(_POLITE + r"(?:please )?type(?: in| out)?[,:]? (.+)$", re.I | re.S)
_PRESS = re.compile(_POLITE + r"(?:please )?(?:press|hit|push)(?: the)? (.+?)(?: key| keys| button)?$")
_CLICK = re.compile(_POLITE + r"(?:please )?(?:click|tap)(?: on)?(?: the)? (.+?)"
                    r"(?: button| link| tab| menu| option| item| box)?$")
_SCROLL = re.compile(_POLITE + r"(?:please )?scroll (up|down)(?: a bit| a little| more)?$")
_LIST = re.compile(_POLITE + r"(?:please )?(?:what can i (?:click|press)|what (?:buttons|options) are there|"
                   r"list the buttons|read the buttons)$")
_DEICTIC = {"this", "that", "it", "here", "there", "them"}

VK = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "escape": 0x1B, "esc": 0x1B, "backspace": 0x08,
    "delete": 0x2E, "space": 0x20, "spacebar": 0x20, "up": 0x26, "down": 0x28, "left": 0x25,
    "right": 0x27, "home": 0x24, "end": 0x23, "page up": 0x21, "page down": 0x22,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c - 32 for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
}
MODS = {"control": 0x11, "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "windows": 0x5B, "win": 0x5B}
RISKY_KEYS = {"alt+f4", "ctrl+w", "ctrl+shift+w", "delete", "shift+delete", "ctrl+enter", "ctrl+d"}


def parse_keys(spoken: str) -> list[str] | None:
    """'control plus s' -> ['ctrl', 's']; None if it isn't a key we know."""
    words = re.sub(r"\b(plus|and|then)\b|[+-]", " ", spoken.lower()).split()
    words = ["ctrl" if w in ("control", "ctrl") else "win" if w in ("windows", "win") else w for w in words]
    keys, i = [], 0
    while i < len(words):
        two = " ".join(words[i:i + 2])
        if two in VK:
            keys.append(two)
            i += 2
            continue
        if words[i] not in VK and words[i] not in MODS:
            return None
        keys.append(words[i])
        i += 1
    if not keys or any(k in MODS for k in keys[-1:]) or sum(k not in MODS for k in keys) != 1:
        return None  # exactly one real key, modifiers first
    return keys


def parse(text: str) -> tuple[str, str] | None:
    """('type', text) | ('keys', 'ctrl+s') | ('click', name) | ('scroll', 'down') | ('list', '') | None."""
    if m := _TYPE.match(text.strip()):  # keep the user's capitals and punctuation
        return ("type", m.group(1).strip())
    t = normalize(text)
    if _LIST.match(t):
        return ("list", "")
    if m := _SCROLL.match(t):
        return ("scroll", m.group(1))
    if m := _PRESS.match(t):
        keys = parse_keys(m.group(1))
        return ("keys", "+".join(keys)) if keys else ("click", m.group(1))
    if m := _CLICK.match(t):
        return ("click", m.group(1))
    return None


# -- the target window ---------------------------------------------------------
def foreground_window() -> int:
    return user32.GetForegroundWindow() or 0


def window_title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_exe(hwnd: int) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
        return buf.value.rsplit("\\", 1)[-1]
    finally:
        kernel32.CloseHandle(handle)


def check_window(hwnd: int) -> str:
    """The window's title, or LookupError if Jarvis must not touch it."""
    if not hwnd or not user32.IsWindow(hwnd):
        raise LookupError("I don't see a window to work in. Click the window you want, then ask again")
    title, exe = window_title(hwnd), window_exe(hwnd)
    if _BLOCKED_PROCESSES.match(exe) or _BLOCKED_APPS.search(title):
        raise LookupError(f"I won't control {title or exe} for safety. Click the window you want, then ask again")
    return title or exe


def bring_to_front(hwnd: int) -> None:
    """Keys go to the front window, so make sure it is ours before sending any."""
    if foreground_window() != hwnd:
        # Windows only lets the app with the latest input take the foreground: send a key no app uses.
        _send([(0xE8, 0, 0), (0xE8, 0, _KEYUP)])
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.1)
    if foreground_window() != hwnd:
        raise LookupError(f"I couldn't bring {window_title(hwnd)} to the front. Click it, then ask again")


# -- keyboard (SendInput) ------------------------------------------------------
class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):  # only here so the union has the right size
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


_KEYUP, _UNICODE = 0x0002, 0x0004


def _send(events: list[tuple[int, int, int]]) -> None:
    """events: (virtual key, scan code, flags)."""
    arr = (_INPUT * len(events))(*[_INPUT(type=1, ki=_KEYBDINPUT(vk, scan, flags, 0, 0)) for vk, scan, flags in events])
    if user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)) != len(events):
        raise OSError(f"Windows blocked the key presses (error {ctypes.get_last_error()})")


def send_keys(keys: list[str]) -> None:
    codes = [MODS.get(k) or VK[k] for k in keys]
    _send([(c, 0, 0) for c in codes] + [(c, 0, _KEYUP) for c in reversed(codes)])


def type_text(text: str) -> None:
    """One character at a time, as real key presses where the keyboard layout has the key.

    Batched Unicode-only input lost letters in Windows 11 Notepad ("three" came out "eeeee").
    """
    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            send_keys(["enter"])
        elif (scan := user32.VkKeyScanW(ord(ch))) not in (-1, 0xFFFF) and not scan & 0x600:  # no Ctrl/Alt
            vk, shift = scan & 0xFF, scan & 0x100
            _send(([(0x10, 0, 0)] if shift else []) + [(vk, 0, 0), (vk, 0, _KEYUP)]
                  + ([(0x10, 0, _KEYUP)] if shift else []))
        else:
            data = ch.encode("utf-16-le")
            for i in range(0, len(data), 2):  # emoji and other surrogate pairs need both halves
                unit = int.from_bytes(data[i:i + 2], "little")
                _send([(0, unit, _UNICODE), (0, unit, _UNICODE | _KEYUP)])
        time.sleep(0.005)


# -- UI Automation -------------------------------------------------------------
_uia = None
_CLICKABLE = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50019, 50024, 50031}  # button..split button
_EDITS = {50003, 50004}  # combo box, edit: "click the search box" means focus it


def uia():
    global _uia
    if _uia is None:
        import comtypes.client

        mod = comtypes.client.GetModule("UIAutomationCore.dll")
        _uia = (mod, comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=mod.IUIAutomation))
    return _uia


def focused_is_password() -> bool:
    try:
        return bool(uia()[1].GetFocusedElement().CurrentIsPassword)
    except Exception:
        return False


def clickable_elements(hwnd: int, limit: int = 400) -> list:
    mod, auto = uia()
    cond = auto.CreateAndCondition(
        auto.CreatePropertyCondition(30010, True),  # IsEnabled
        auto.CreatePropertyCondition(30022, False),  # IsOffscreen
    )
    found = auto.ElementFromHandle(hwnd).FindAll(4, cond)  # TreeScope_Descendants
    out = []
    for i in range(found.Length):
        el = found.GetElement(i)
        if el.CurrentControlType in _CLICKABLE and el.CurrentName.strip():
            out.append(el)
            if len(out) >= limit:
                break
    return out


def find_element(hwnd: int, name: str):
    """Best match for a spoken name: exact, then starts with, then contains."""
    want = normalize(name)
    elements = [(normalize(el.CurrentName), el) for el in clickable_elements(hwnd)]
    for test in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n):
        if hits := [el for n, el in elements if n and test(n)]:
            return hits[0]
    raise LookupError(f"I can't find {name} in this window. Say \"what can I click\" to hear the options")


def activate(el) -> None:
    mod, _ = uia()
    if el.CurrentControlType in _EDITS:
        el.SetFocus()
        return
    for pattern_id, iface, method in (
        (10000, mod.IUIAutomationInvokePattern, "Invoke"),
        (10015, mod.IUIAutomationTogglePattern, "Toggle"),
        (10010, mod.IUIAutomationSelectionItemPattern, "Select"),
        (10005, mod.IUIAutomationExpandCollapsePattern, "Expand"),
        (10018, mod.IUIAutomationLegacyIAccessiblePattern, "DoDefaultAction"),
    ):
        if pattern := el.GetCurrentPattern(pattern_id):
            getattr(pattern.QueryInterface(iface), method)()
            return
    raise LookupError(f"{el.CurrentName} can't be clicked this way")


# -- what Brain calls ----------------------------------------------------------
class NeedsConfirmation(Exception):
    """Raised instead of acting; Brain asks the question and runs it again on yes."""


def run(intent: tuple[str, str], hwnd: int, confirmed: bool = False) -> str:
    kind, arg = intent
    title = check_window(hwnd)
    if kind == "list":
        names = list(dict.fromkeys(el.CurrentName.strip() for el in clickable_elements(hwnd, 60)))[:12]
        return f"In {title} I can click: " + ", ".join(names) + "." if names else f"I don't see anything to click in {title}."
    if kind == "click":
        if arg in _DEICTIC:
            raise LookupError("Tell me the name of the button, like \"click Save\"")
        el = find_element(hwnd, arg)
        label = el.CurrentName.strip()
        if not confirmed and RISKY_NAMES.search(label):
            raise NeedsConfirmation(f"Shall I click {label} in {title}? Say yes to confirm.")
        activate(el)  # UI Automation clicks without needing the window in front
        return f"Clicked {label}."
    bring_to_front(hwnd)
    if kind == "type":
        if focused_is_password():
            raise LookupError("That's a password box. I never type passwords; please type it yourself")
        if len(arg) > MAX_TYPED_CHARS:
            raise LookupError(f"That's too long to type; I stop at {MAX_TYPED_CHARS} characters")
        type_text(arg)
        return "Typed it."
    if kind == "keys":
        if not confirmed and arg in RISKY_KEYS:
            raise NeedsConfirmation(f"Pressing {arg} in {title} may close or delete something. Say yes to confirm.")
        send_keys(arg.split("+"))
        return f"Pressed {arg}."
    if kind == "scroll":
        send_keys(["page " + arg])
        return f"Scrolled {arg}."
    raise ValueError(kind)
