"""Telethon user-account login and DM sending.

The Bot API cannot log in with a phone number, receive a login code, or handle a
2FA password: those belong to a *user account*. This module runs a Telethon
client on its own asyncio loop so the sync bot code can drive it.

Login flow (driven by bot.py):
    start_login(uid, phone)      -> Telegram sends the code to that account
    submit_code(uid, code)       -> "ok" or "2fa" (SessionPasswordNeededError)
    submit_password(uid, pw)     -> session string
    finish(uid)                  -> session string (no-2FA path)

Sending:
    send_dm(uid, session, target_id, text) -> True/False
"""
import asyncio
import logging
import os
import threading

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

log = logging.getLogger("userbot")

API_ID = int(os.environ.get("API_ID", "0") or 0)
API_HASH = os.environ.get("API_HASH", "").strip()

_loop = None
_thread = None
_loop_lock = threading.Lock()

_pending = {}   # bot user id -> {"client", "phone", "hash"}
_clients = {}   # bot user id -> connected TelegramClient (logged in)


def configured():
    """True when API_ID and API_HASH are set, so account login can work."""
    return bool(API_ID and API_HASH)


def _ensure_loop():
    global _loop, _thread
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(target=_loop.run_forever, name="userbot-loop", daemon=True)
            _thread.start()
    return _loop


def _run(coro, timeout=90):
    loop = _ensure_loop()
    return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout)


async def _new_client():
    client = TelegramClient(StringSession(), API_ID, API_HASH)
    await client.connect()
    return client


def start_login(uid, phone):
    """Ask Telegram to send a login code to `phone`. Returns the code hash."""
    async def go():
        st = _pending.get(uid)
        if st is None:
            client = await _new_client()
            st = {"client": client, "phone": phone, "hash": None}
            _pending[uid] = st
        st["phone"] = phone
        sent = await st["client"].send_code_request(phone)
        st["hash"] = sent.phone_code_hash
        return st["hash"]
    return _run(go())


def submit_code(uid, code):
    """Sign in with the code. Returns "ok" or "2fa"."""
    async def go():
        st = _pending.get(uid)
        if not st:
            raise RuntimeError("no login in progress")
        try:
            await st["client"].sign_in(phone=st["phone"], code=code, phone_code_hash=st["hash"])
        except SessionPasswordNeededError:
            return "2fa"
        return "ok"
    return _run(go())


def finish(uid):
    """Save the session after a successful no-2FA login and disconnect."""
    async def go():
        st = _pending.pop(uid, None)
        if not st:
            raise RuntimeError("no login in progress")
        client = st["client"]
        me = await client.get_me()
        session = client.session.save()
        await client.disconnect()
        return _who(session, me)
    return _run(go())


def _who(session, me):
    name = " ".join(x for x in ((me.first_name or ""), (me.last_name or "")) if x).strip()
    return {"session": session, "id": me.id, "name": name or "Account",
            "username": me.username or ""}


def submit_password(uid, password):
    """Complete a 2FA login and return the session details."""
    async def go():
        st = _pending.get(uid)
        if not st:
            raise RuntimeError("no login in progress")
        client = st["client"]
        await client.sign_in(password=password)
        me = await client.get_me()
        session = client.session.save()
        await client.disconnect()
        _pending.pop(uid, None)
        return _who(session, me)
    return _run(go())


def cancel(uid):
    """Drop a half-finished login."""
    async def go():
        st = _pending.pop(uid, None)
        if st:
            try:
                await st["client"].disconnect()
            except Exception:
                pass
    try:
        _run(go(), timeout=15)
    except Exception:
        pass


def _client_for(uid, session_str):
    client = _clients.get(uid)
    if client is None or client.session.save() != session_str:
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        _clients[uid] = client
    return client


def send_dm(uid, session_str, target_id, text):
    """Send a DM as the logged-in user account. Returns True on success."""
    if not configured() or not session_str:
        return False

    async def go():
        client = _client_for(uid, session_str)
        if not client.is_connected():
            await client.connect()
        if not await client.is_user_authorized():
            return False
        await client.send_message(int(target_id), text)
        return True

    try:
        return _run(go(), timeout=45)
    except Exception as e:
        log.warning("userbot send_dm failed: %s", type(e).__name__)
        return False
