"""Telethon user-account login, channel resolution, join-request handling and DM sending.

The Bot API cannot log in with a phone number, receive a login code, or handle a
2FA password: those belong to a *user account*. This module runs a Telethon
client on its own asyncio loop so the sync bot code can drive it.

Login flow (driven by bot.py):
    start_login(uid, phone)      -> Telegram sends the code to that account
    submit_code(uid, code)       -> "ok" or "2fa" (SessionPasswordNeededError)
    submit_password(uid, pw)     -> session details
    finish(uid)                  -> session details (no-2FA path)

Channel work (all done as the logged-in account, never as the bot):
    resolve_channel(uid, session, link) -> {chat_id, title, is_admin, pending:[ids]}
    fetch_pending(uid, session, chat_id) -> [user ids]
    approve_requests(uid, session, chat_id, user_ids) -> approved count
    send_dms(uid, session, targets, text) -> {target: True/False}
"""
import asyncio
import logging
import os
import re
import threading

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession
from telethon.tl.functions.messages import (
    CheckChatInviteRequest,
    GetChatInviteImportersRequest,
    HideChatJoinRequestRequest,
)
from telethon.tl.types import InputUser, InputUserEmpty

log = logging.getLogger("userbot")

API_ID = int(os.environ.get("API_ID", "0") or 0)
API_HASH = os.environ.get("API_HASH", "").strip()

_loop = None
_thread = None
_loop_lock = threading.Lock()

_pending = {}   # bot user id -> {"client", "phone", "hash"}
_clients = {}   # bot user id -> connected TelegramClient (logged in)

LINK_RE = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/(.+)", re.I)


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


# ===================== login =====================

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


# ===================== client reuse =====================

def _client_for(uid, session_str):
    client = _clients.get(uid)
    if client is None or client.session.save() != session_str:
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        _clients[uid] = client
    return client


async def _ready(uid, session_str):
    """Return a connected, authorised client or None."""
    if not configured() or not session_str:
        return None
    client = _client_for(uid, session_str)
    if not client.is_connected():
        await client.connect()
    if not await client.is_user_authorized():
        return None
    return client


# ===================== channel resolution =====================

async def _entity_from_link(client, link):
    """Turn a t.me link, @username, invite link or numeric id into a Telegram entity."""
    link = (link or "").strip()
    if not link:
        raise ValueError("empty link")
    if re.fullmatch(r"-?\d+", link):
        return await client.get_entity(int(link))
    if link.startswith("@"):
        return await client.get_entity(link)

    m = LINK_RE.search(link)
    path = (m.group(1) if m else link).strip().strip("/")
    # strip query string / trailing bits
    path = path.split("?")[0].split("#")[0]

    if path.startswith("+"):
        inv = await client(CheckChatInviteRequest(path[1:]))
        if getattr(inv, "chat", None) is not None:
            return inv.chat
        raise RuntimeError("not a member of this private channel")
    if path.startswith("joinchat/"):
        inv = await client(CheckChatInviteRequest(path.split("/", 1)[1]))
        if getattr(inv, "chat", None) is not None:
            return inv.chat
        raise RuntimeError("not a member of this private channel")
    return await client.get_entity(path)


async def _importers(client, entity, requested=True):
    """All join-request importers (pending when requested=True), paginated.

    Returns a list of dicts: {"user_id", "date", "name", "username"}.
    The importer record itself carries no name, so the users are resolved in
    batches afterwards; a user that cannot be resolved keeps a None name.
    """
    out, offset_date, offset_user = [], None, InputUserEmpty()
    for _ in range(50):                      # hard cap: 50 pages x 100 = 5000
        res = await client(GetChatInviteImportersRequest(
            peer=entity, offset_date=offset_date, offset_user=offset_user,
            limit=100, requested=requested))
        batch = list(getattr(res, "importers", []) or [])
        if not batch:
            break
        out.extend(batch)
        last = batch[-1]
        # offset_user must be an InputUser, not a bare int
        offset_date = last.date
        offset_user = InputUser(user_id=last.user_id, access_hash=0)
        if len(batch) < 100:
            break

    # Resolve display names in batches of 100 (one round trip per batch).
    names = {}
    ids = [i.user_id for i in out]
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        try:
            users = await client.get_users(chunk)
        except Exception as e:
            log.info("get_users batch failed: %s", type(e).__name__)
            continue
        for u in users or []:
            if u is None:
                continue
            full = " ".join(p for p in (getattr(u, "first_name", None),
                                        getattr(u, "last_name", None)) if p).strip()
            names[u.id] = (full or getattr(u, "username", None) or str(u.id),
                           getattr(u, "username", None))

    rows = []
    for i in out:
        name, uname = names.get(i.user_id, (None, None))
        rows.append({
            "user_id": i.user_id,
            "date": int(i.date.timestamp()) if getattr(i, "date", None) else None,
            "name": name,
            "username": uname,
        })
    return rows


def resolve_channel(uid, session_str, link):
    """Resolve a link as the logged-in account and check that account is admin.

    Returns {"chat_id", "title", "is_admin", "pending": [user ids]} or
    {"error": "..."} when it cannot be used.
    """
    async def go():
        client = await _ready(uid, session_str)
        if client is None:
            return {"error": "Your account is not connected. Use Add Account first."}
        try:
            entity = await _entity_from_link(client, link)
        except Exception as e:
            log.info("resolve link failed: %s", type(e).__name__)
            return {"error": "I could not open that link. Check it is correct and that your "
                             "logged-in account is a member of that channel/group."}
        try:
            perms = await client.get_permissions(entity, "me")
        except Exception as e:
            log.info("permissions failed: %s", type(e).__name__)
            return {"error": "I could not read your permissions in that channel."}
        is_admin = bool(perms and (perms.is_admin or perms.is_creator))
        if not is_admin:
            return {"error": "You are not an admin of that channel/group. "
                             "Only an admin can see and message join requests."}
        try:
            importers = await _importers(client, entity, requested=True)
        except Exception as e:
            log.info("importers failed: %s", type(e).__name__)
            return {"error": "You are an admin, but I could not read the join requests. "
                             "Make sure your account has the 'Add users' / invite permission."}
        pending = [i for i in importers if i.get("user_id")]
        title = getattr(entity, "title", None) or getattr(entity, "username", None) or "Channel"
        return {"chat_id": entity.id, "title": title, "is_admin": True, "pending": pending}

    try:
        return _run(go(), timeout=120)
    except Exception as e:
        log.warning("resolve_channel failed: %s", type(e).__name__)
        return {"error": "Telegram did not answer. Try again in a moment."}


def fetch_pending(uid, session_str, chat_id):
    """Re-read the pending join requests for a channel.

    Returns a list of {"user_id", "date", "name", "username"} dicts, or None.
    """
    async def go():
        client = await _ready(uid, session_str)
        if client is None:
            return None
        entity = await client.get_entity(int(chat_id))
        importers = await _importers(client, entity, requested=True)
        return [i for i in importers if i.get("user_id")]

    try:
        return _run(go(), timeout=120)
    except Exception as e:
        log.warning("fetch_pending failed: %s", type(e).__name__)
        return None


def approve_requests(uid, session_str, chat_id, user_ids):
    """Approve pending join requests as the account. Returns how many succeeded."""
    async def go():
        client = await _ready(uid, session_str)
        if client is None:
            return 0
        entity = await client.get_entity(int(chat_id))
        ok = 0
        for target in user_ids:
            try:
                await client(HideChatJoinRequestRequest(
                    peer=entity, user_id=int(target), approved=True))
                ok += 1
            except Exception as e:
                log.info("approve %s failed: %s", target, type(e).__name__)
            await asyncio.sleep(0.4)
        return ok

    try:
        return _run(go(), timeout=max(120, len(user_ids) * 5))
    except Exception as e:
        log.warning("approve_requests failed: %s", type(e).__name__)
        return 0


def send_dms(uid, session_str, targets, text, delay=1.5):
    """Send `text` to each target as the logged-in account.

    Returns {target: True/False}. A per-target failure never stops the batch.
    """
    async def go():
        client = await _ready(uid, session_str)
        if client is None:
            return {t: False for t in targets}
        out = {}
        for target in targets:
            try:
                await client.send_message(int(target), text)
                out[target] = True
            except Exception as e:
                log.info("dm %s failed: %s", target, type(e).__name__)
                out[target] = False
            await asyncio.sleep(delay)
        return out

    try:
        return _run(go(), timeout=max(120, len(targets) * 8))
    except Exception as e:
        log.warning("send_dms failed: %s", type(e).__name__)
        return {t: False for t in targets}


def send_dm(uid, session_str, target_id, text):
    """Send a single DM as the logged-in user account. Returns True on success."""
    return bool(send_dms(uid, session_str, [target_id], text, delay=0).get(target_id))
