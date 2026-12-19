"""Jarvis's outside accounts (Gmail, Twilio, phone numbers), stored on this laptop only.

Settings live in %USERPROFILE%\\.openjarvis\\jarvis-accounts.json. Secrets in it
(the Gmail app password, the Twilio auth token) are encrypted with Windows
DPAPI, so only this Windows user on this PC can read them. Fill it in with
``.venv\\Scripts\\python.exe desktop_agent\\setup_accounts.py``.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
from pathlib import Path

ACCOUNTS_FILE = Path.home() / ".openjarvis" / "jarvis-accounts.json"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _Blob()
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    # flag 1 = CRYPTPROTECT_UI_FORBIDDEN: never pop up a prompt
    if not fn(ctypes.byref(blob_in), None, None, None, None, 1, ctypes.byref(blob_out)):
        raise OSError("Windows could not " + ("encrypt" if encrypt else "decrypt") + " the secret")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def protect(secret: str) -> str:
    return base64.b64encode(_dpapi(secret.encode(), encrypt=True)).decode()


def unprotect(stored: str) -> str:
    return _dpapi(base64.b64decode(stored), encrypt=False).decode()


def load() -> dict:
    return json.loads(ACCOUNTS_FILE.read_text(encoding="utf-8")) if ACCOUNTS_FILE.exists() else {}


def save(data: dict) -> None:
    ACCOUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACCOUNTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, ACCOUNTS_FILE)


def phone_number(raw: str) -> str:
    """'(410) 555-0123' -> '+14105550123'. US numbers may skip the +1."""
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+") and 8 <= len(digits) <= 15:
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    raise ValueError(f"{raw!r} doesn't look like a phone number; include the country code, e.g. +1 410 555 0123")
