"""Connect Jarvis to Gmail (read-only) and Twilio (phone calls). Run it yourself:

    .venv\\Scripts\\python.exe desktop_agent\\setup_accounts.py

Passwords are typed into a hidden prompt, checked, then stored encrypted
(Windows DPAPI) in %USERPROFILE%\\.openjarvis\\jarvis-accounts.json. Press
Enter to keep what is already saved for any question.
"""

from __future__ import annotations

import getpass
import imaplib
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import accounts  # noqa: E402


def ask(prompt: str, current: str = "") -> str:
    shown = f" [{current}]" if current else ""
    return input(f"{prompt}{shown}: ").strip() or current


def ask_number(prompt: str, current: str = "") -> str:
    while True:
        raw = ask(prompt, current)
        if not raw:
            return ""
        try:
            return accounts.phone_number(raw)
        except ValueError as e:
            print(f"  {e}")


def setup_gmail(data: dict) -> None:
    g = data.get("gmail", {})
    print("\n== Gmail (read-only) ==")
    print("Needs Google 2-Step Verification. Create an app password named 'Jarvis' at")
    print("https://myaccount.google.com/apppasswords and paste it below (it stays hidden).")
    address = ask("Gmail address", g.get("address", ""))
    if not address:
        return
    pw = getpass.getpass("App password (Enter to keep the saved one): ").replace(" ", "")
    if not pw and g.get("app_password"):
        pw = accounts.unprotect(g["app_password"])
    if not pw:
        print("  Skipped Gmail: no app password.")
        return
    try:
        imap = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
        imap.login(address, pw)
        imap.logout()
    except Exception as e:
        print(f"  Gmail sign-in failed ({e}). Nothing saved for Gmail; try again.")
        return
    data["gmail"] = {"address": address, "app_password": accounts.protect(pw)}
    print("  Gmail connected.")


def setup_twilio(data: dict) -> None:
    t = data.get("twilio", {})
    print("\n== Twilio (phone calls) ==")
    print("At https://console.twilio.com copy the Account SID and Auth Token, get a Twilio")
    print("phone number, and on a trial account verify your own number first.")
    sid = ask("Account SID", t.get("sid", ""))
    if not sid:
        return
    token = getpass.getpass("Auth Token (Enter to keep the saved one): ").strip()
    if not token and t.get("token"):
        token = accounts.unprotect(t["token"])
    if not token:
        print("  Skipped Twilio: no auth token.")
        return
    r = httpx.get(f"https://api.twilio.com/2010-04-01/Accounts/{sid}.json", auth=(sid, token), timeout=30)
    if r.status_code != 200:
        print(f"  Twilio rejected those details ({r.status_code}). Nothing saved for Twilio; try again.")
        return
    from_number = ask_number("Your Twilio phone number (calls come from it)", t.get("from", ""))
    data["twilio"] = {"sid": sid, "token": accounts.protect(token), "from": from_number}
    print("  Twilio connected.")


def setup_numbers(data: dict) -> None:
    print("\n== Who Jarvis may call ==")
    data["me"] = ask_number("Your own phone number", data.get("me", ""))
    contacts: dict[str, str] = data.get("contacts", {})
    if contacts:
        print("Approved contacts: " + ", ".join(f"{n} {v}" for n, v in contacts.items()))
    print("Add approved contacts (Jarvis always asks you before calling them).")
    print("Enter a name and number; a blank name finishes. Type 'remove NAME' to remove one.")
    while True:
        name = input("Contact name: ").strip().lower()
        if not name:
            break
        if name.startswith("remove "):
            contacts.pop(name[7:].strip(), None)
            continue
        number = ask_number(f"{name}'s number")
        if number:
            contacts[name] = number
    data["contacts"] = contacts


def main() -> None:
    data = accounts.load()
    setup_gmail(data)
    setup_twilio(data)
    setup_numbers(data)
    accounts.save(data)
    print(f"\nSaved to {accounts.ACCOUNTS_FILE}. Restart the Jarvis server and Jarvis Desktop.")


if __name__ == "__main__":
    main()
