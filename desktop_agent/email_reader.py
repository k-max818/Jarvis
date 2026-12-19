"""Read-only Gmail search for Jarvis, over IMAP with an app password.

The mailbox is opened with EXAMINE (read-only) and messages are fetched with
BODY.PEEK, so nothing is marked read, moved, deleted or sent.
"""

from __future__ import annotations

import email
import imaplib
import re
from dataclasses import dataclass
from email.header import decode_header, make_header
from email.policy import default as default_policy
from email.utils import parsedate_to_datetime
from html import unescape

import accounts

MAX_BODY_BYTES = 200_000  # enough for the text part; skips most of any attachment


@dataclass
class Mail:
    sender: str
    subject: str
    date: str
    text: str


def _header(value: str | None) -> str:
    return str(make_header(decode_header(value))) if value else ""


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    return unescape(re.sub(r"<[^>]+>", " ", html))


def parse_message(raw: bytes) -> Mail:
    msg = email.message_from_bytes(raw, policy=default_policy)
    text = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            text = part.get_content()
            if part.get_content_type() == "text/html":
                text = _html_to_text(text)
    except Exception:  # truncated or odd MIME: the subject still helps
        pass
    try:
        date = parsedate_to_datetime(msg["Date"]).strftime("%a %b %d")
    except Exception:
        date = ""
    return Mail(_header(msg["From"]), _header(msg["Subject"]), date, re.sub(r"\s+", " ", text).strip())


def gmail_query(topic: str, sender: str = "", days: int = 7) -> str:
    """Gmail search syntax, as typed in Gmail's own search box."""
    parts = [topic.strip()] if topic.strip() else []
    if sender:
        parts.append(f"from:({sender})")
    parts.append(f"newer_than:{days}d -in:sent -in:chats")
    return " ".join(parts)


def search(topic: str, sender: str = "", days: int = 7, limit: int = 8) -> list[Mail]:
    """Newest matching messages first. Raises LookupError if Gmail isn't set up."""
    g = accounts.load().get("gmail")
    if not g:
        raise LookupError("Gmail isn't connected yet. Run setup_accounts.py on the laptop.")
    imap = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
    try:
        imap.login(g["address"], accounts.unprotect(g["app_password"]))
        imap.select('"[Gmail]/All Mail"', readonly=True)  # EXAMINE: read-only
        query = gmail_query(topic, sender, days).replace("\\", "").replace('"', "")
        status, data = imap.search(None, "X-GM-RAW", f'"{query}"')
        if status != "OK":
            raise RuntimeError(f"Gmail search failed: {status}")
        ids = data[0].split()[-limit:][::-1]
        mails = []
        for msg_id in ids:
            status, parts = imap.fetch(msg_id, f"(BODY.PEEK[]<0.{MAX_BODY_BYTES}>)")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            if raw:
                mails.append(parse_message(raw))
        return mails
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def digest(mails: list[Mail], chars_each: int = 600) -> str:
    """Compact text of the messages for the model to summarize."""
    return "\n\n".join(
        f"{i}. From: {m.sender}\nDate: {m.date}\nSubject: {m.subject}\n{m.text[:chars_each]}"
        for i, m in enumerate(mails, 1)
    )
