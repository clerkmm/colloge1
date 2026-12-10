import email
import imaplib
import os
import re
from email.header import decode_header

GMAIL_USER = os.environ.get("GMAIL_USER", "").strip()
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "").strip()

def _decode_str(s):
    if not s:
        return ""
    parts = decode_header(s)
    out = []
    for text, enc in parts:
        if isinstance(text, bytes):
            out.append(text.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(text)
    return "".join(out)

def _extract_body(msg):
    body = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype in ("text/plain", "text/html"):
                payload = part.get_payload(decode=True)
                if payload:
                    text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
                    text = re.sub(r"<[^>]+>", " ", text)
                    body.append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            text = payload.decode(msg.get_content_charset() or "utf-8", errors="ignore")
            text = re.sub(r"<[^>]+>", " ", text)
            body.append(text)
    return " ".join(body)

def verify_fampay_utr(utr: str, expected_amount: int):
    """Checks Gmail INBOX for a FamPay / UPI credit email containing the exact UTR and amount."""
    utr = re.sub(r"\D", "", str(utr))
    if len(utr) < 10:
        return False, "Invalid UTR format (must be 12 digits)."

    if not GMAIL_USER or not GMAIL_APP_PASSWORD:
        return False, "Gmail credentials not configured on server."

    try:
        mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        mail.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        mail.select("INBOX")

        status, messages = mail.search(None, f'TEXT "{utr}"')
        if status != "OK" or not messages[0]:
            mail.logout()
            return False, "UTR not found in Gmail yet."

        msg_ids = messages[0].split()[-10:]
        amt_patterns = [
            rf"(?:₹|rs\.?|inr)\s*{expected_amount}(?:\.00)?\b",
            rf"\b{expected_amount}(?:\.00)?\s*(?:₹|rs\.?|inr)\b",
            rf"received\s+(?:₹|rs\.?|inr)?\s*{expected_amount}\b",
            rf"credited\s+(?:with\s+)?(?:₹|rs\.?|inr)?\s*{expected_amount}\b",
        ]

        for mid in reversed(msg_ids):
            _, data = mail.fetch(mid, "(RFC822)")
            for response_part in data:
                if isinstance(response_part, tuple):
                    msg = email.message_from_bytes(response_part[1])
                    sender = _decode_str(msg.get("From", "")).lower()
                    subject = _decode_str(msg.get("Subject", "")).lower()
                    body = _extract_body(msg).lower()
                    full_text = f"{sender} {subject} {body}"

                    if "sent" in subject and "received" not in subject:
                        continue
                    if utr not in re.sub(r"\s+", "", full_text):
                        continue

                    for pat in amt_patterns:
                        if re.search(pat, full_text, re.IGNORECASE):
                            mail.logout()
                            return True, f"Verified ₹{expected_amount} via FamPay/UPI email (UTR: {utr})."

        mail.logout()
        return False, f"UTR found, but ₹{expected_amount} credit confirmation did not match."
    except Exception as e:
        return False, f"Mail check error: {e}"
