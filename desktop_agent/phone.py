"""Phone calls for Jarvis through Twilio: a spoken message, read in a British voice.

Jarvis may only call the user's own number and the approved contacts saved by
setup_accounts.py. Calls to anyone but the user need a spoken "yes" first
(handled in brain.py), and every call to someone else says it is from an AI
assistant.
"""

from __future__ import annotations

from xml.sax.saxutils import escape

import httpx

import accounts

VOICE = "Polly.Brian"  # British male, closest Twilio voice to Jarvis


def twiml(message: str) -> str:
    said = escape(message)
    return (
        f'<Response><Pause length="1"/><Say voice="{VOICE}">{said}</Say><Pause length="2"/>'
        f'<Say voice="{VOICE}">Once more. {said}</Say><Say voice="{VOICE}">Goodbye.</Say></Response>'
    )


def resolve(who: str) -> tuple[str, str]:
    """'me' or an approved contact name -> (spoken name, number). LookupError if not allowed."""
    data = accounts.load()
    who = who.strip().lower()
    if who in ("me", "myself", "my phone", "my cell"):
        if not data.get("me"):
            raise LookupError("I don't have your phone number yet. Add it with setup_accounts.py.")
        return "you", data["me"]
    contacts = data.get("contacts", {})
    if who in contacts:
        return who.title(), contacts[who]
    raise LookupError(f"{who.title()} isn't on your approved contacts, so I won't call them.")


def call(number: str, message: str, client: httpx.Client | None = None) -> str:
    """Start the call; returns Twilio's call SID. Raises LookupError if Twilio isn't set up."""
    data = accounts.load()
    allowed = {data.get("me")} | set(data.get("contacts", {}).values())
    if number not in allowed:  # second guard, in case a caller skipped resolve()
        raise LookupError("That number isn't approved.")
    t = data.get("twilio")
    if not t or not t.get("from"):
        raise LookupError("Twilio isn't connected yet. Run setup_accounts.py on the laptop.")
    http = client or httpx.Client(timeout=30)
    r = http.post(
        f"https://api.twilio.com/2010-04-01/Accounts/{t['sid']}/Calls.json",
        auth=(t["sid"], accounts.unprotect(t["token"])),
        data={"To": number, "From": t["from"], "Twiml": twiml(message)},
    )
    if r.status_code >= 400:
        detail = r.json().get("message", "") if r.headers.get("content-type", "").startswith("application/json") else ""
        raise RuntimeError(f"Twilio refused the call ({r.status_code}). {detail}".strip())
    return r.json().get("sid", "")
