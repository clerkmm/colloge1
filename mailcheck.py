"""Look for a FamPay payment email in Gmail by UTR (and amount) over IMAP."""
import email
import imaplib
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime


def configured():
    return bool(os.environ.get("GMAIL_USER") and os.environ.get("GMAIL_APP_PASSWORD"))


def _text(msg):
    parts = []
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html"):
            try:
                body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
            except Exception:
                continue
            parts.append(re.sub(r"<[^>]+>", " ", body) if part.get_content_type() == "text/html" else body)
    return re.sub(r"\s+", " ", " ".join(parts))


def fetch_messages(utr):
    """Return recent emails that mention the UTR as dicts: sender, subject, date, text."""
    box = imaplib.IMAP4_SSL("imap.gmail.com", timeout=30)
    try:
        box.login(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
        if box.select('"[Gmail]/All Mail"', readonly=True)[0] != "OK":
            box.select("INBOX", readonly=True)
        status, data = box.search(None, "X-GM-RAW", f'"{utr} newer_than:3d"')
        out = []
        for num in (data[0].split() if status == "OK" and data and data[0] else [])[-5:]:
            _, raw = box.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(raw[0][1])
            try:
                when = parsedate_to_datetime(msg["Date"])
            except Exception:
                when = None
            out.append({"sender": str(make_header(decode_header(msg.get("From", "")))),
                        "subject": str(make_header(decode_header(msg.get("Subject", "")))),
                        "date": when, "text": _text(msg)})
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass


AMOUNT = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", re.I)


def check(utr, amount):
    """(True, note) when a recent mail from the allowed sender has this UTR and amount."""
    if not configured():
        return False, "gmail not configured"
    try:
        mails = fetch_messages(utr)
    except Exception as e:
        return False, f"gmail error: {type(e).__name__}"
    sender = os.environ.get("FAMPAY_SENDER", "").lower().strip()
    for m in mails:
        blob = m["subject"] + " " + m["text"]
        if utr not in re.sub(r"[\s-]", "", blob) and utr not in blob:
            continue
        if sender and sender not in m["sender"].lower():
            continue
        if m["date"] and datetime.now(timezone.utc) - m["date"].astimezone(timezone.utc) > timedelta(days=3):
            continue
        for found in AMOUNT.findall(blob):
            try:
                if Decimal(found.replace(",", "")) == Decimal(amount):
                    return True, f"matched mail from {m['sender'][:40]}"
            except InvalidOperation:
                pass
        return False, "UTR found but amount differs"
    return False, "no matching mail yet"
