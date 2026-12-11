"""Join Request DM bot: welcome DMs for channel join requests, credits, premium, UPI payments, admin panel."""
import hashlib
import hmac
import html
import json
import logging
import os
import queue
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import requests

import db
import mailcheck
import userbot
from qr import png as qr_png

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

# ===================== SETTINGS (environment variables) =====================
ADMINS = {int(x) for x in re.findall(r"\d+", os.environ.get("ADMIN_ID", ""))}
UPI_ID = os.environ.get("UPI_ID", "").strip()
UPI_NAME = os.environ.get("UPI_NAME", "Premium").strip()
SUPPORT_URL = os.environ.get("SUPPORT_URL", "").strip()
OWN_BOT_URL = os.environ.get("OWN_BOT_URL", "").strip()
DB_PATH = os.environ.get("DB_PATH", "bot.db")
AUTO_TRIES = int(os.environ.get("AUTO_TRIES", "9"))      # Gmail checks per payment
AUTO_WAIT = float(os.environ.get("AUTO_WAIT", "20"))     # seconds between checks
DEFAULT_SETS = ("http_coldyultra_by_fStikBot,Patriot_Pack,vector_icons_by_fStikBot,"
                "Stiklarm_by_fStikBot,Iam_Hacker7_by_fStikBot")
EMOJI_SETS = [s.strip() for s in os.environ.get("EMOJI_SETS", DEFAULT_SETS).split(",") if s.strip()]

PLANS = {1: ("1 Day", 15), 2: ("2 Days", 20), 7: ("1 Week", 50), 30: ("1 Month", 100)}
FREE_CREDITS, WEEK, REF_BONUS = 100, 7 * 86400, 25
DEFAULT_WELCOME = "👋 Hi {name}! Thanks for requesting to join {channel}. We received your request and will review it soon."
IST = timezone(timedelta(hours=5, minutes=30))

BASE, BOT_USERNAME = "", ""
SESSION = requests.Session()
LAST_ERR = ""
STATE = {}          # user id -> (kind, data) while the bot waits for typed input
EMOJI, POOL = {}, []
EMOJI_RE = re.compile("(?:[0-9#*]️?⃣|[\U0001F300-\U0001FAFF☀-➿⭐⭕⌚-⏿⬅-⬇]️?)")


# ===================== Telegram API and premium emoji =====================

def api(method, files=None, **params):
    global LAST_ERR
    LAST_ERR = ""
    params = {k: v for k, v in params.items() if v is not None}
    try:
        if files:
            data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
            r = SESSION.post(BASE + method, data=data, files=files, timeout=60).json()
        else:
            r = SESSION.post(BASE + method, json=params, timeout=30).json()
    except (requests.RequestException, ValueError) as e:
        LAST_ERR = type(e).__name__          # never log the URL: it contains the token
        log.warning("%s: network error (%s)", method, LAST_ERR)
        return None
    if r.get("ok"):
        return r["result"]
    LAST_ERR = r.get("description", "")
    wait = r.get("parameters", {}).get("retry_after")
    if wait and wait <= 5 and not files:
        time.sleep(wait)
        return api(method, **params)
    log.info("%s failed: %s", method, LAST_ERR)
    return None


def load_emoji():
    for name in EMOJI_SETS:
        pack, n = api("getStickerSet", name=name), 0
        for st in (pack or {}).get("stickers", []):
            if st.get("custom_emoji_id"):
                n += 1
                POOL.append(st["custom_emoji_id"])
                if st.get("emoji"):
                    EMOJI.setdefault(st["emoji"].replace("️", ""), st["custom_emoji_id"])
        log.info("emoji set %s: %d custom emoji%s", name, n, "" if n else " (not a custom emoji set?)")


def resolve(char):
    key = char.replace("️", "")
    if key in EMOJI:
        return EMOJI[key]
    if not POOL or key[-1:] == "⃣":
        return None
    return POOL[sum(map(ord, key)) % len(POOL)]


def fancy(text):
    def swap(m):
        cid = resolve(m.group(0))
        return f'<tg-emoji emoji-id="{cid}">{m.group(0)}</tg-emoji>' if cid else m.group(0)
    return EMOJI_RE.sub(swap, text) if POOL else text


def fancy_rows(rows):
    out = []
    for row in rows:
        new = []
        for b in row:
            b = dict(b)
            m = EMOJI_RE.match(b["text"])
            cid = resolve(m.group(0)) if m else None
            if cid:
                b["icon_custom_emoji_id"] = cid
                b["text"] = b["text"][m.end():].strip() or "⠀"
            new.append(b)
        out.append(new)
    return out


def deliver(method, text, rows=None, key="text", files=None, **extra):
    """Send with premium emoji; if Telegram refuses (owner has no Premium) send normal emoji."""
    def attempt(use_fancy):
        body = fancy(text) if use_fancy else text
        markup = {"inline_keyboard": fancy_rows(rows) if use_fancy else rows} if rows else None
        return api(method, files=files, parse_mode="HTML", reply_markup=markup,
                   link_preview_options={"is_disabled": True} if not files else None, **{key: body}, **extra)
    if POOL:
        r = attempt(True)
        if r or "not modified" in LAST_ERR:
            return r
    return attempt(False)


def send(chat_id, text, rows=None):
    return deliver("sendMessage", text, rows, chat_id=chat_id)


def show(cq, text, rows):
    """Edit the menu message in place (or send a new one when it can't be edited)."""
    m = cq["message"]
    r = deliver("editMessageText", text, rows, chat_id=m["chat"]["id"], message_id=m["message_id"])
    if not r and "not modified" not in LAST_ERR:
        send(m["chat"]["id"], text, rows)


def btn(text, data, style=None):
    b = {"text": text, "callback_data": data}
    if style:
        b["style"] = style
    return b


def url_btn(text, url, style=None):
    b = {"text": text, "url": url}
    if style:
        b["style"] = style
    return b


# ===================== users, credits, premium =====================

def now():
    return int(time.time())


def when(ts):
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y, %I:%M %p")


def esc(s):
    return html.escape(str(s or ""))


def touch_user(u):
    """Create or refresh the user row from a Telegram user object."""
    name = (u.get("first_name") or "User")[:40]
    db.run("INSERT OR IGNORE INTO users(id,name,username,joined,credits,credits_reset) VALUES(?,?,?,?,?,?)",
           (u["id"], name, u.get("username"), now(), FREE_CREDITS, now()))
    db.run("UPDATE users SET name=?, username=? WHERE id=?", (name, u.get("username"), u["id"]))
    return user(u["id"])


def user(uid):
    """User row with the weekly credit reset applied."""
    with db.LOCK:
        row = db.one("SELECT * FROM users WHERE id=?", (uid,))
        if row and not row["premium_until"] > now() and now() - row["credits_reset"] >= WEEK:
            db.run("UPDATE users SET credits=?, credits_reset=?, warned=0 WHERE id=?", (FREE_CREDITS, now(), uid))
            row = db.one("SELECT * FROM users WHERE id=?", (uid,))
        return row


def premium(row):
    return row["premium_until"] > now()


def left(row):
    return row["credits"] + row["bonus"]


def spend(uid):
    with db.LOCK:
        row = user(uid)
        if premium(row):
            return True
        if row["credits"] > 0:
            db.run("UPDATE users SET credits=credits-1 WHERE id=?", (uid,))
        elif row["bonus"] > 0:
            db.run("UPDATE users SET bonus=bonus-1 WHERE id=?", (uid,))
        else:
            return False
        return True


def grant(uid, days):
    with db.LOCK:
        row = user(uid)
        base = max(now(), row["premium_until"])
        until = base + days * 86400
        db.run("UPDATE users SET premium_until=? WHERE id=?", (until, uid))
        return until


def plan_line(row):
    if premium(row):
        return f"👑 Premium until {when(row['premium_until'])}"
    return f"💎 Free Plan • {left(row)} credits (resets {when(row['credits_reset'] + WEEK)})"


# ===================== menus =====================

def main_menu(uid):
    row = user(uid)
    uname = f"@{esc(row['username'])}" if row["username"] else esc(row["name"])
    text = (f"🏠 <b>Main Menu</b>\n\n──────────────\n🆔 <code>{uid}</code> | 👤 {uname}\n{plan_line(row)}\n"
            f"──────────────\n\nChoose an option 👇")
    rows = [
        [btn("📨 Join Request DM", "ch|dm", "success")],
        [btn("✅ Accept Pending", "ch|acc", "success"), btn("👤 Add Account", "addacct", "primary")],
        [btn("✉️ Set Message", "setmsg", "success"), btn("📋 Preview Message", "preview", "primary")],
        [btn("💬 Set Auto Reply", "setauto", "success"), btn("📊 My Stats", "stats", "primary")],
        [btn("👤 My Account", "acct", "primary"), btn("🎁 Redeem Code", "redeem", "success")],
        [btn("👑 Go VIP Premium", "vip", "success")],
        [btn("🔗 Refer & Earn", "refer", "success")],
        [btn("📖 How to Use", "how", "primary")],
    ]
    last = []
    if SUPPORT_URL:
        last.append(url_btn("💬 Support", SUPPORT_URL, "primary"))
    if OWN_BOT_URL:
        last.append(url_btn("🤖 Create Your Own Bot", OWN_BOT_URL))
    if last:
        rows.append(last)
    if uid in ADMINS:
        rows.append([btn("🛠 Admin Panel", "adm", "danger")])
    return text, rows


HOME = [[btn("🏠 Main Menu", "home", "primary")]]

HOW = ("📖 <b>How to use</b>\n\n"
       "1️⃣ Tap <b>Add Account</b> and log in with the Telegram account that will send the DMs.\n"
       "2️⃣ Tap <b>Join Request DM</b> and send the link of your channel or group.\n"
       "3️⃣ You must be an <b>admin</b> of that channel — I check your logged-in account, not the bot.\n"
       "4️⃣ I count every join request that is already pending there.\n"
       "5️⃣ Tap <b>Set Message</b> to write the DM. Use {name} and {channel}.\n"
       "6️⃣ Choose how many requests to message and I send the DM to each one.\n\n"
       f"🎯 Each DM costs 1 credit. Free users get {FREE_CREDITS} credits every week. Premium is unlimited.\n"
       "✅ <b>Accept Pending</b> is a separate option in the main menu.")


def channels_of(uid):
    return db.q("SELECT * FROM channels WHERE owner_id=? ORDER BY added", (uid,))


def account_of(uid):
    return db.one("SELECT * FROM accounts WHERE owner_id=?", (uid,))


def account_line(uid):
    a = account_of(uid)
    if not a:
        return "👤 Account: <b>not connected</b>"
    who = f"@{esc(a['tg_username'])}" if a["tg_username"] else esc(a["tg_name"] or a["phone"])
    return f"👤 Account: <b>{who}</b> (<code>{esc(a['phone'])}</code>)"


def send_dm(uid, target_id, text):
    """Send a DM as the user's logged-in account. Falls back to the bot if none."""
    a = account_of(uid)
    if a and a["session"]:
        return userbot.send_dm(uid, a["session"], target_id, text)
    return bool(api("sendMessage", chat_id=target_id, text=text))


def pending_count(chat_id):
    return db.one("SELECT COUNT(*) c FROM pending WHERE chat_id=? AND status='pending'", (chat_id,))["c"]


def pending_rows(chat_id, limit=20):
    """Pending requests with a display name and the date they asked to join."""
    return db.q("SELECT user_id, name, username, req_ts, ts FROM pending "
                "WHERE chat_id=? AND status='pending' "
                "ORDER BY COALESCE(req_ts, ts) DESC LIMIT ?", (chat_id, limit))


def requester_label(r):
    """'Name (@username)' with a sensible fallback when the name is unknown."""
    name = (r["name"] or "").strip()
    uname = (r["username"] or "").strip()
    if name and uname:
        return f"{esc(name)} (@{esc(uname)})"
    if name:
        return esc(name)
    if uname:
        return f"@{esc(uname)}"
    return f"<code>{r['user_id']}</code>"


def pending_list_text(chat_id, title, limit=20):
    """Build the 'who is waiting' list shown before sending the DMs."""
    total = pending_count(chat_id)
    rows = pending_rows(chat_id, limit)
    if not total:
        return (f"📋 <b>Pending join requests</b>\n📢 {esc(title)}\n\n"
                "⏳ Nobody is waiting right now.\n"
                "New requests appear here as people ask to join."), total
    lines = [f"📋 <b>Pending join requests</b>",
             f"📢 {esc(title)}",
             f"⏳ Waiting: <b>{total}</b>",
             ""]
    for i, r in enumerate(rows, 1):
        ts = r["req_ts"] or r["ts"]
        stamp = when(ts) if ts else "date unknown"
        lines.append(f"{i}. {requester_label(r)}\n     🕒 {stamp}")
    if total > len(rows):
        lines.append(f"\n… and <b>{total - len(rows)}</b> more.")
    return "\n".join(lines), total


def channel_panel(ch):
    n = pending_count(ch["chat_id"])
    text = (f"📢 <b>{esc(ch['title'])}</b>\n\n"
            f"🔗 {esc(ch['link'] or 'link not saved')}\n"
            f"⏳ Pending join requests: <b>{n}</b>\n"
            f"📨 Join Request DM: <b>{'ON' if ch['dm_on'] else 'OFF'}</b>\n"
            f"⚡ Auto-accept after DM: <b>{'ON' if ch['auto_accept'] else 'OFF'}</b>")
    cid = ch["chat_id"]
    rows = [[btn(f"📋 View Pending List ({n})", f"plist|{cid}", "primary")],
            [btn(f"📨 Send DMs ({n})", f"send|{cid}", "success")],
            [btn("🔄 Refresh Count", f"chp|{cid}", "primary")],
            [btn(f"📨 DM: {'ON ✅' if ch['dm_on'] else 'OFF ❌'}", f"tg|dm|{cid}", "success" if ch["dm_on"] else "danger")],
            [btn(f"⚡ Auto-accept: {'ON ✅' if ch['auto_accept'] else 'OFF ❌'}", f"tg|auto|{cid}",
                 "success" if ch["auto_accept"] else "danger")],
            [btn("◀️ Back", "ch|dm", "primary")]]
    return text, rows


# ===================== join requests =====================

def on_my_chat_member(u):
    """The bot no longer connects channels by being added as admin.

    Channels are added by the user sending a link (see add_channel_by_link), and
    admin rights are checked on the *logged-in user account*, not on the bot.
    This handler only cleans up when the bot is removed from a chat.
    """
    chat, new = u["chat"], u["new_chat_member"]
    if chat.get("type") not in ("channel", "supergroup", "group"):
        return
    if new["status"] in ("left", "kicked"):
        db.run("DELETE FROM channels WHERE chat_id=?", (chat["id"],))
        db.run("DELETE FROM pending WHERE chat_id=?", (chat["id"],))


def on_join_request(r):
    chat, who = r["chat"], r["from"]
    ch = db.one("SELECT * FROM channels WHERE chat_id=?", (chat["id"],))
    if not ch:
        return
    dm_chat = r.get("user_chat_id", who["id"])
    full = " ".join(p for p in (who.get("first_name"), who.get("last_name")) if p).strip()
    db.run("INSERT INTO pending(chat_id,user_id,user_chat_id,ts,status,name,username,req_ts) "
           "VALUES(?,?,?,?,'pending',?,?,?) "
           "ON CONFLICT(chat_id,user_id) DO UPDATE SET "
           "name=COALESCE(excluded.name, pending.name), "
           "username=COALESCE(excluded.username, pending.username), "
           "req_ts=COALESCE(excluded.req_ts, pending.req_ts)",
           (chat["id"], who["id"], dm_chat, now(), full or None, who.get("username"), now()))
    owner = user(ch["owner_id"])
    if not owner:
        return
    if ch["dm_on"]:
        if left(owner) > 0 or premium(owner):
            text = (owner["welcome"] or DEFAULT_WELCOME).replace("{name}", who.get("first_name", "there")).replace("{channel}", ch["title"] or "the channel")
            if send_dm(owner["id"], dm_chat, text):
                spend(owner["id"])
                db.run("UPDATE users SET sent=sent+1 WHERE id=?", (owner["id"],))
                db.run("INSERT OR REPLACE INTO dm_sources(user_id,owner_id,ts) VALUES(?,?,?)", (who["id"], owner["id"], now()))
            else:
                db.run("UPDATE users SET failed=failed+1 WHERE id=?", (owner["id"],))
        elif not owner["warned"]:
            db.run("UPDATE users SET warned=1 WHERE id=?", (owner["id"],))
            send(owner["id"], f"⚠️ Your free credits are finished, so new requests are not getting a DM.\nCredits reset on {when(owner['credits_reset'] + WEEK)}.\n👑 Go VIP for unlimited DMs.",
                 [[btn("👑 Go VIP Premium", "vip", "success")]])
    if ch["auto_accept"]:
        acc = account_of(owner["id"])
        if acc and acc["session"]:
            if userbot.approve_requests(owner["id"], acc["session"], chat["id"], [who["id"]]):
                db.run("UPDATE pending SET status='accepted' WHERE chat_id=? AND user_id=?", (chat["id"], who["id"]))
                db.run("UPDATE users SET accepted=accepted+1 WHERE id=?", (owner["id"],))


def accept_pending(uid, chat_id, n, reply_to):
    """Approve pending join requests as the logged-in user account."""
    acc = account_of(uid)
    if not acc or not acc["session"]:
        return send(reply_to, "⚠️ <b>Connect your account first.</b>\n"
                              "Approving requests is done by your own Telegram account.",
                    [[btn("👤 Add Account", "addacct", "success")], *HOME])
    rows = db.q("SELECT user_id FROM pending WHERE chat_id=? AND status='pending' ORDER BY ts LIMIT ?", (chat_id, n))
    if not rows:
        return send(reply_to, "⏳ No pending requests to accept.", HOME)
    ids = [r["user_id"] for r in rows]
    ok = userbot.approve_requests(uid, acc["session"], chat_id, ids)
    for target in ids:
        db.run("UPDATE pending SET status='accepted' WHERE chat_id=? AND user_id=?", (chat_id, target))
    db.run("UPDATE users SET accepted=accepted+? WHERE id=?", (ok, uid))
    send(reply_to, f"✅ <b>Accept Pending finished</b>\n\n🎯 Accepted: <b>{ok}</b>\n❌ Skipped (expired or already joined): <b>{len(ids) - ok}</b>", HOME)


# ===================== channel by link =====================

def sync_pending(chat_id, requests):
    """Store the pending join requests read from Telegram, keeping old rows.

    `requests` is a list of {"user_id", "date", "name", "username"} dicts (the
    shape userbot returns). A bare int is still accepted for older callers.
    """
    n = 0
    for item in requests:
        if isinstance(item, dict):
            target = item.get("user_id")
            name, uname, req_ts = item.get("name"), item.get("username"), item.get("date")
        else:
            target, name, uname, req_ts = item, None, None, None
        if not target:
            continue
        db.run("INSERT INTO pending(chat_id,user_id,user_chat_id,ts,status,name,username,req_ts) "
               "VALUES(?,?,?,?,'pending',?,?,?) "
               "ON CONFLICT(chat_id,user_id) DO UPDATE SET "
               "name=COALESCE(excluded.name, pending.name), "
               "username=COALESCE(excluded.username, pending.username), "
               "req_ts=COALESCE(excluded.req_ts, pending.req_ts)",
               (chat_id, target, target, now(), name, uname, req_ts))
        n += 1
    return n


def add_channel_by_link(uid, link, reply_to):
    """Resolve a channel link as the logged-in account, verify admin, count requests."""
    acc = account_of(uid)
    if not acc or not acc["session"]:
        return send(reply_to, "⚠️ <b>Connect your account first.</b>\n\n"
                              "Join-request DMs are sent from your own Telegram account, "
                              "so log in with Add Account before adding a channel.",
                    [[btn("👤 Add Account", "addacct", "success")], *HOME])
    send(reply_to, "🔎 <b>Checking the link...</b>\nVerifying that your account is an admin there.")
    res = userbot.resolve_channel(uid, acc["session"], link)
    if res.get("error"):
        return send(reply_to, f"❌ <b>Could not add that channel</b>\n\n{esc(res['error'])}",
                    [[btn("🔗 Try Another Link", "ch|dm", "success")], *HOME])
    cid, title = res["chat_id"], res["title"]
    other = db.one("SELECT owner_id FROM channels WHERE chat_id=?", (cid,))
    if other and other["owner_id"] != uid:
        return send(reply_to, f"ℹ️ <b>{esc(title)}</b> is already connected to another user.", HOME)
    db.run("INSERT INTO channels(chat_id,title,owner_id,added,link) VALUES(?,?,?,?,?) "
           "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, link=excluded.link",
           (cid, title, uid, now(), link.strip()))
    n = sync_pending(cid, res["pending"])
    ch = db.one("SELECT * FROM channels WHERE chat_id=?", (cid,))
    send(reply_to, f"✅ <b>{esc(title)}</b> added!\n\n"
                   f"👤 Your account is an admin there.\n"
                   f"⏳ Pending join requests found: <b>{n}</b>", HOME)
    listing, _ = pending_list_text(cid, title)
    send(reply_to, listing, [[btn(f"📨 Send DMs ({n})", f"send|{cid}", "success")]] if n else None)
    return send(reply_to, *channel_panel(ch))


def refresh_and_offer(uid, cid, reply_to):
    """Re-read pending requests from Telegram, then offer how many to message."""
    ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
    acc = account_of(uid)
    if not ch or not acc or not acc["session"]:
        return send(reply_to, "⚠️ Channel or account not found. Add the channel again.", HOME)
    ids = userbot.fetch_pending(uid, acc["session"], cid)
    if ids is None:
        return send(reply_to, "❌ <b>Could not read the join requests.</b>\n\n"
                              "Make sure your account is still an admin there and has the "
                              "invite permission.",
                    [[btn("🔄 Try Again", f"send|{cid}", "success")], *HOME])
    n = sync_pending(cid, ids)
    row = user(uid)
    avail = "unlimited (Premium)" if premium(row) else f"{left(row)} credits"
    if not n:
        return send(reply_to, f"⏳ <b>No pending join requests</b> in <b>{esc(ch['title'])}</b> right now.\n\n"
                              "New requests will appear here as people ask to join.",
                    [[btn("🔄 Refresh", f"send|{cid}", "primary")], *HOME])
    listing, _ = pending_list_text(cid, ch["title"])
    rows = [[btn(f"📨 10", f"snd|{cid}|10", "success"), btn("📨 50", f"snd|{cid}|50", "success"),
             btn("📨 100", f"snd|{cid}|100", "success")],
            [btn(f"📨 All ({n})", f"snd|{cid}|{n}", "success")],
            [btn("◀️ Back", f"chp|{cid}", "primary")]]
    return send(reply_to, f"{listing}\n\n"
                          f"💎 Your balance: <b>{avail}</b>\n\n"
                          "How many requests should I message?", rows)


def bulk_send(uid, cid, n, reply_to):
    """Send the welcome DM to up to n pending requests, spending 1 credit each."""
    ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
    acc = account_of(uid)
    if not ch or not acc or not acc["session"]:
        return send(reply_to, "⚠️ Channel or account not found.", HOME)
    row = user(uid)
    targets = [r["user_id"] for r in db.q(
        "SELECT user_id FROM pending WHERE chat_id=? AND status='pending' ORDER BY ts LIMIT ?",
        (cid, n))]
    if not targets:
        return send(reply_to, "⏳ No pending requests to message.", HOME)
    if not premium(row):
        budget = left(row)
        if budget <= 0:
            return send(reply_to, "⚠️ <b>You are out of credits.</b>\n\n"
                                  f"Free users get {FREE_CREDITS} credits every week. "
                                  "Go VIP for unlimited DMs.",
                        [[btn("💎 Go VIP Premium", "vip", "success")], *HOME])
        targets = targets[:budget]
    text = (row["welcome"] or DEFAULT_WELCOME).replace("{channel}", ch["title"] or "the channel")
    results = userbot.send_dms(uid, acc["session"], targets, text)
    ok = sum(1 for v in results.values() if v)
    for target, good in results.items():
        if good:
            spend(uid)
            db.run("UPDATE pending SET status='sent' WHERE chat_id=? AND user_id=?", (cid, target))
            db.run("INSERT OR REPLACE INTO dm_sources(user_id,owner_id,ts) VALUES(?,?,?)",
                   (target, uid, now()))
        else:
            # leave it pending so the user can retry; no credit was spent
            db.run("UPDATE pending SET status='pending' WHERE chat_id=? AND user_id=?", (cid, target))
    db.run("UPDATE users SET sent=sent+?, failed=failed+? WHERE id=?",
           (ok, len(results) - ok, uid))
    row = user(uid)
    bal = "unlimited (Premium)" if premium(row) else f"{left(row)} credits left"
    return send(reply_to, f"✅ <b>DMs finished</b>\n\n"
                          f"📨 Sent: <b>{ok}</b>\n"
                          f"❌ Failed: <b>{len(results) - ok}</b>\n"
                          f"💎 {bal}",
                [[btn("📨 Send More", f"send|{cid}", "success")], *HOME])


# ===================== payments =====================

def order(oid):
    return db.one("SELECT * FROM orders WHERE id=?", (oid,))


def pay_caption(o):
    label, amount = PLANS[o["days"]]
    return (f"💳 <b>Pay ₹{amount} for {label}</b>\n\n🆔 Order: <code>{o['id']}</code>\n"
            f"🏦 UPI ID: <code>{esc(UPI_ID)}</code>\n💰 Amount: <b>₹{amount}</b>\n\n"
            "1️⃣ Scan this QR in any UPI app (amount is filled in).\n2️⃣ Pay exactly the amount.\n"
            "3️⃣ Tap <b>I have paid</b> and send your 12-digit UTR number"
            + (" (or a screenshot)." if o["mode"] == "manual" else "."))


def send_qr(chat_id, o):
    amount = PLANS[o["days"]][1]
    link = (f"upi://pay?pa={quote(UPI_ID, safe='@')}&pn={quote(UPI_NAME)}&am={amount}.00&cu=INR"
            f"&tn={quote('Order ' + o['id'])}")
    rows = [[btn("✅ I have paid", f"paid|{o['id']}", "success")], [btn("❌ Cancel", f"cancel|{o['id']}", "danger")]]
    r = deliver("sendPhoto", pay_caption(o), rows, key="caption",
                files={"photo": ("pay.png", qr_png(link), "image/png")}, chat_id=chat_id)
    if not r:
        send(chat_id, pay_caption(o) + f"\n\n🔗 <code>{esc(link)}</code>", rows)


def admin_card(o, note=""):
    u = db.one("SELECT * FROM users WHERE id=?", (o["user_id"],))
    label, amount = PLANS[o["days"]]
    uname = f"@{esc(u['username'])}" if u and u["username"] else esc(u["name"] if u else "?")
    text = (f"💳 <b>Payment to verify</b>\n\n🆔 Order: <code>{o['id']}</code>\n👤 {uname} (<code>{o['user_id']}</code>)\n"
            f"📦 {label} • ₹{amount}\n🔖 UTR: <code>{esc(o['utr'] or 'not sent')}</code>\n"
            f"🧾 Mode: {o['mode']}{' • ' + esc(note) if note else ''}\n📸 Screenshot: {'yes' if o['proof'] else 'no'}")
    rows = [[btn("✅ Approve", f"ap|{o['id']}", "success"), btn("❌ Reject", f"rj|{o['id']}", "danger")]]
    return text, rows


def to_review(oid, note="", user_text=None):
    db.run("UPDATE orders SET status='review', note=? WHERE id=?", (note, oid))
    o = order(oid)
    send(o["user_id"], user_text or "⏳ <b>Payment submitted.</b>\nAn admin will check it shortly. You will get a message here.", HOME)
    text, rows = admin_card(o, note)
    for a in ADMINS:
        if o["proof"]:
            deliver("sendPhoto", text, rows, key="caption", chat_id=a, photo=o["proof"])
        else:
            send(a, text, rows)


def approve(oid, by):
    if not db.run("UPDATE orders SET status='approved' WHERE id=? AND status!='approved'", (oid,)):
        return False
    o = order(oid)
    until = grant(o["user_id"], o["days"])
    send(o["user_id"], f"🎉 <b>Payment confirmed!</b>\n\n👑 Premium is active until <b>{when(until)}</b>.\nEnjoy unlimited DMs!", HOME)
    log.info("order %s approved by %s", oid, by)
    return True


def auto_verify(oid):
    note = ""
    for i in range(AUTO_TRIES):
        o = order(oid)
        if not o or o["status"] != "verifying":
            return
        used = db.one("SELECT 1 FROM orders WHERE utr=? AND status='approved' AND id!=?", (o["utr"], oid))
        if used:
            return to_review(oid, "UTR already used on another order", "⚠️ This UTR was already used. An admin will check it.")
        ok, note = mailcheck.check(o["utr"], o["amount"])
        if ok:
            approve(oid, "auto")
            return
        if note.startswith(("gmail", "UTR found")):
            break
        time.sleep(AUTO_WAIT)
    to_review(oid, f"auto check: {note}",
              "⏳ <b>We couldn't confirm the payment automatically yet.</b>\nAn admin has been notified and will approve it once the money is received.")


def submit_utr(uid, oid, utr=None, photo=None):
    o = order(oid)
    if not o or o["user_id"] != uid or o["status"] not in ("awaiting", "verifying", "review"):
        return send(uid, "This order is closed. Start again from Go VIP Premium.", HOME)
    if utr:
        if db.one("SELECT 1 FROM orders WHERE utr=? AND status='approved'", (utr,)):
            return send(uid, "⚠️ This UTR was already used. Check the number and send it again.")
        db.run("UPDATE orders SET utr=? WHERE id=?", (utr, oid))
    if photo:
        db.run("UPDATE orders SET proof=? WHERE id=?", (photo, oid))
    STATE.pop(uid, None)
    if o["mode"] == "auto" and mailcheck.configured() and utr:
        db.run("UPDATE orders SET status='verifying' WHERE id=?", (oid,))
        send(uid, "🔎 <b>Checking your payment...</b>\nThis can take up to 3 minutes. You will get a message here.", HOME)
        threading.Thread(target=auto_verify, args=(oid,), daemon=True).start()
    else:
        to_review(oid, "auto mode, Gmail not set up" if o["mode"] == "auto" else "")


# ===================== message input =====================

def on_message(m):
    if m["chat"].get("type") != "private" or "from" not in m:
        return
    uid, text = m["from"]["id"], (m.get("text") or "").strip()
    row = touch_user(m["from"])
    if row["banned"] and uid not in ADMINS:
        return send(uid, "🚫 You are blocked from using this bot.")
    if text.startswith("/"):
        cmd = text.split()[0][1:].split("@")[0].lower()
        STATE.pop(uid, None)
        if cmd == "start":
            arg = text.split()[1] if len(text.split()) > 1 else ""
            if arg.startswith("ref_") and arg[4:].isdigit() and int(arg[4:]) != uid and row["referred_by"] is None \
                    and db.one("SELECT 1 FROM users WHERE id=?", (int(arg[4:]),)) and row["joined"] >= now() - 120:
                ref = int(arg[4:])
                db.run("UPDATE users SET referred_by=? WHERE id=?", (ref, uid))
                db.run("UPDATE users SET bonus=bonus+? WHERE id=?", (REF_BONUS, ref))
                send(ref, f"🎉 A new user joined with your link! You got <b>+{REF_BONUS}</b> bonus credits.")
            return send(uid, *main_menu(uid))
        if cmd == "menu":
            return send(uid, *main_menu(uid))
        if cmd == "admin" and uid in ADMINS:
            return send(uid, *admin_menu())
        return
    st = STATE.get(uid)
    if not st:
        src = db.one("SELECT owner_id, ts FROM dm_sources WHERE user_id=?", (uid,))
        if src and text:
            owner = db.one("SELECT autoreply FROM users WHERE id=?", (src["owner_id"],))
            if owner and owner["autoreply"] and src["ts"] and now() - src["ts"] < 3600 * 6:
                db.run("UPDATE dm_sources SET ts=0 WHERE user_id=?", (uid,))   # reply once per DM
                return api("sendMessage", chat_id=uid, text=owner["autoreply"])
        return send(uid, "Use the menu below 👇", HOME)
    kind, data = st
    if kind == "utr":
        o = order(data)
        if m.get("photo") and o and o["mode"] == "manual":
            return submit_utr(uid, data, photo=m["photo"][-1]["file_id"])
        digits = re.sub(r"\D", "", text)
        if len(digits) != 12:
            return send(uid, "❗ A UTR has exactly <b>12 digits</b>. Send it again" + (", or send a screenshot." if o and o["mode"] == "manual" else "."))
        return submit_utr(uid, data, utr=digits)
    if not text:
        return send(uid, "Please send text.")
    if kind == "acct_phone":
        return start_account_login(uid, text)
    if kind == "acct_code":
        return submit_account_code(uid, text)
    if kind == "acct_pass":
        return submit_account_password(uid, text)
    if kind == "ch_link":
        STATE.pop(uid, None)
        return add_channel_by_link(uid, text, uid)
    STATE.pop(uid, None)
    if kind == "setmsg":
        db.run("UPDATE users SET welcome=? WHERE id=?", (text[:1000], uid))
        return send(uid, "✅ <b>Welcome message saved!</b>\nTap Preview Message to see it.", HOME)
    if kind == "setauto":
        db.run("UPDATE users SET autoreply=? WHERE id=?", (text[:1000], uid))
        return send(uid, "✅ <b>Auto reply saved!</b>\nPeople who reply to your DM will get it once.", HOME)
    if kind == "redeem":
        code = text.upper()
        if db.run("UPDATE codes SET used_by=?, used_at=? WHERE code=? AND used_by IS NULL", (uid, now(), code)):
            days = db.one("SELECT days FROM codes WHERE code=?", (code,))["days"]
            until = grant(uid, days)
            return send(uid, f"🎁 <b>Code redeemed!</b>\n👑 Premium until {when(until)}", HOME)
        return send(uid, "❌ Invalid or already used code.", HOME)
    if uid not in ADMINS:
        return
    if kind in ("adm_give", "adm_rm", "adm_ban"):
        if not text.isdigit() or not db.one("SELECT 1 FROM users WHERE id=?", (int(text),)):
            return send(uid, "❗ I don't know that user ID. They must have started the bot.", [[btn("🛠 Admin Panel", "adm", "danger")]])
        target = int(text)
        if kind == "adm_give":
            return send(uid, f"👑 Give premium to <code>{target}</code> for how long?",
                        [[btn(f"{lbl} (₹{amt})", f"gv|{target}|{d}", "success")] for d, (lbl, amt) in PLANS.items()])
        if kind == "adm_rm":
            db.run("UPDATE users SET premium_until=0 WHERE id=?", (target,))
            return send(uid, f"✅ Premium removed from <code>{target}</code>.", [[btn("🛠 Admin Panel", "adm", "danger")]])
        flag = 0 if db.one("SELECT banned FROM users WHERE id=?", (target,))["banned"] else 1
        db.run("UPDATE users SET banned=? WHERE id=?", (flag, target))
        return send(uid, f"{'🚫 Banned' if flag else '✅ Unbanned'} <code>{target}</code>.", [[btn("🛠 Admin Panel", "adm", "danger")]])
    if kind == "adm_bcast":
        STATE[uid] = ("bc_ready", text)
        return send(uid, f"📣 <b>Preview</b>\n\n{esc(text)}\n\nSend to all users?",
                    [[btn("✅ Send now", "bc_ok", "success"), btn("❌ Cancel", "adm", "danger")]])


# ===================== account login (Telethon user account) =====================

def start_account_login(uid, raw):
    """Step 1: user typed a phone number or ID. Ask Telegram to send the code."""
    if not userbot.configured():
        STATE.pop(uid, None)
        return send(uid, "⚠️ <b>Account login is not configured.</b>\n\n"
                         "The bot owner must set <code>API_ID</code> and <code>API_HASH</code> "
                         "(from my.telegram.org) in the environment.", HOME)
    phone = re.sub(r"[^\d+]", "", raw)
    if not phone:
        return send(uid, "❗ Send a phone number in international format, e.g. <code>+919876543210</code>.")
    if not phone.startswith("+"):
        phone = "+" + phone
    try:
        userbot.start_login(uid, phone)
    except Exception as e:
        log.warning("start_login failed: %s", type(e).__name__)
        STATE.pop(uid, None)
        return send(uid, "❌ <b>Could not send the login code.</b>\n\n"
                         "Check the number is correct and in international format, then try again.",
                    [[btn("👤 Add Account", "addacct", "primary")], *HOME])
    STATE[uid] = ("acct_code", phone)
    return send(uid, f"📨 <b>Login code sent</b>\n\nTelegram sent a code to <code>{esc(phone)}</code> "
                     "(in the Telegram app, not SMS).\n\n"
                     "Send the code with spaces, e.g. <code>1 2 3 4 5</code>.",
                [[btn("❌ Cancel", "acct_cancel", "danger")]])


def submit_account_code(uid, raw):
    """Step 2: user typed the spaced code. Sign in, or ask for 2FA."""
    code = re.sub(r"\D", "", raw)
    if not code:
        return send(uid, "❗ Send the digits of the code, e.g. <code>1 2 3 4 5</code>.")
    try:
        result = userbot.submit_code(uid, code)
    except Exception as e:
        log.warning("submit_code failed: %s", type(e).__name__)
        STATE.pop(uid, None)
        return send(uid, "❌ <b>That code was not accepted.</b>\n\nIt may be wrong or expired. Start again.",
                    [[btn("👤 Add Account", "addacct", "primary")], *HOME])
    if result == "2fa":
        prev = STATE.get(uid)
        phone = prev[1] if prev and prev[0] == "acct_code" else ""
        STATE[uid] = ("acct_pass", phone)
        return send(uid, "🔐 <b>Two-step verification</b>\n\nThis account has a 2FA password. "
                         "Send it now.",
                    [[btn("❌ Cancel", "acct_cancel", "danger")]])
    return _save_account(uid)


def submit_account_password(uid, password):
    """Step 3 (only when Telegram asks): finish the 2FA login."""
    try:
        info = userbot.submit_password(uid, password)
    except Exception as e:
        log.warning("submit_password failed: %s", type(e).__name__)
        return send(uid, "❌ <b>Wrong 2FA password.</b> Send it again, or cancel.",
                    [[btn("❌ Cancel", "acct_cancel", "danger")]])
    return _save_account(uid, info)


def _save_account(uid, info=None):
    """Store the session and confirm. Called after a successful login."""
    st = STATE.pop(uid, None)
    try:
        if info is None:
            info = userbot.finish(uid)
    except Exception as e:
        log.warning("finish failed: %s", type(e).__name__)
        return send(uid, "❌ Login could not be completed. Start again.",
                    [[btn("👤 Add Account", "addacct", "primary")], *HOME])
    phone = st[1] if st and st[0] in ("acct_code", "acct_pass") and st[1] else ""
    db.run("INSERT INTO accounts(owner_id,phone,session,tg_user_id,tg_name,tg_username,added) "
           "VALUES(?,?,?,?,?,?,?) "
           "ON CONFLICT(owner_id) DO UPDATE SET phone=excluded.phone, session=excluded.session, "
           "tg_user_id=excluded.tg_user_id, tg_name=excluded.tg_name, "
           "tg_username=excluded.tg_username, added=excluded.added",
           (uid, phone, info["session"], info["id"], info["name"], info["username"], now()))
    return send(uid, f"✅ <b>Account connected!</b>\n\n"
                     f"👤 {esc(info['name'])}" + (f" (@{esc(info['username'])})" if info["username"] else "") + "\n\n"
                     "Join-request DMs will now be sent from this account.\n"
                     "Make sure the account is an admin of your channel with the "
                     "<b>Invite Users</b> permission.", HOME)


# ===================== buttons =====================

def admin_menu():
    return ("🛠 <b>Admin Panel</b>", [
        [btn("📊 Bot Stats", "adm_stats", "primary"), btn("💳 Pending Payments", "adm_pend", "success")],
        [btn("👑 Give Premium", "adm_give", "success"), btn("🚫 Remove Premium", "adm_rm", "danger")],
        [btn("🎁 Create Redeem Code", "adm_code", "success"), btn("📣 Broadcast", "adm_bcast", "primary")],
        [btn("⛔ Ban / Unban", "adm_ban", "danger")],
        [btn("🏠 Main Menu", "home", "primary")]])


def on_callback(cq):
    uid, data = cq["from"]["id"], cq.get("data", "")
    row = touch_user(cq["from"])
    popup = None
    try:
        if row["banned"] and uid not in ADMINS:
            popup = "You are blocked."
        else:
            popup = handle(cq, uid, data.split("|"))
    except Exception:
        log.exception("callback failed")
        popup = "Something went wrong."
    finally:
        api("answerCallbackQuery", callback_query_id=cq["id"], text=popup)


def need_admin(uid):
    return None if uid in ADMINS else "Admins only."


def handle(cq, uid, p):
    a = p[0]
    m = cq["message"]
    chat = m["chat"]["id"]
    if a not in ("paid",):
        STATE.pop(uid, None) if a in ("home", "adm") or a.startswith(("ch", "vip", "plan")) else None
    if a == "home":
        return show(cq, *main_menu(uid))
    if a == "how":
        return show(cq, HOW, HOME)
    if a == "addacct":
        acc = account_of(uid)
        cur = f"\n\n{account_line(uid)}" if acc else ""
        STATE[uid] = ("acct_phone", None)
        return show(cq, "👤 <b>Add Account</b>\n\n"
                        "Log in with the Telegram account that should send the join-request DMs."
                        + cur +
                        "\n\nSend the <b>phone number</b> in international format, e.g. "
                        "<code>+919876543210</code>.\n"
                        "Telegram will send a login code to that account.",
                    [[btn("❌ Cancel", "home", "danger")]])
    if a == "acct_cancel":
        userbot.cancel(uid)
        STATE.pop(uid, None)
        return show(cq, "❌ Account login cancelled.", HOME)
    if a == "ch":
        chans = channels_of(uid)
        if not chans:
            STATE[uid] = ("ch_link", None)
            return show(cq, "📢 <b>Join Request DM</b>\n\n"
                            "Send me the <b>link</b> of your channel or group — for example "
                            "<code>https://t.me/yourchannel</code> or a private invite link "
                            "<code>https://t.me/+AbCdEf123</code>.\n\n"
                            "You must be an <b>admin</b> there. I check your logged-in account, "
                            "not the bot — the bot does not need to be in the channel.",
                        [[btn("👤 Add Account", "addacct", "success")], *HOME])
        target = "chp" if p[1] == "dm" else "acc"
        return show(cq, "📢 <b>Choose a channel</b>",
                    [[btn(f"📢 {c['title'][:30]} ({pending_count(c['chat_id'])})", f"{target}|{c['chat_id']}", "primary")] for c in chans]
                    + [[btn("🔗 Add Another Channel Link", "ch|dm", "success")]] + HOME)
    if a == "plist":
        cid = int(p[1])
        ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
        if not ch:
            return "Channel not found."
        listing, n = pending_list_text(cid, ch["title"])
        rows = []
        if n:
            rows.append([btn(f"📨 Send DMs ({n})", f"send|{cid}", "success")])
        rows.append([btn("🔄 Refresh List", f"plist|{cid}", "primary")])
        rows.append([btn("◀️ Back", f"chp|{cid}", "primary")])
        return show(cq, listing, rows)
    if a in ("chp", "tg", "acc", "do"):
        cid = int(p[2] if a == "tg" else p[1])
        ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
        if not ch:
            return "Channel not found."
        if a == "tg":
            col = "dm_on" if p[1] == "dm" else "auto_accept"
            db.run(f"UPDATE channels SET {col}=1-{col} WHERE chat_id=?", (cid,))
            ch = db.one("SELECT * FROM channels WHERE chat_id=?", (cid,))
        if a in ("chp", "tg"):
            return show(cq, *channel_panel(ch))
        if a == "acc":
            n = pending_count(cid)
            if not n:
                return show(cq, f"⏳ No pending requests in <b>{esc(ch['title'])}</b>.", [[btn("◀️ Back", "ch|acc", "primary")]])
            return show(cq, f"✅ <b>Accept Pending</b>\n📢 {esc(ch['title'])}\n⏳ Pending: <b>{n}</b>\n\nHow many should I accept?",
                        [[btn("✅ 10", f"do|{cid}|10", "success"), btn("✅ 50", f"do|{cid}|50", "success"), btn("✅ 100", f"do|{cid}|100", "success")],
                         [btn(f"✅ All ({n})", f"do|{cid}|{n}", "success")], [btn("◀️ Back", "ch|acc", "primary")]])
        threading.Thread(target=accept_pending, args=(uid, cid, int(p[2]), chat), daemon=True).start()
        return show(cq, "⏳ Accepting requests... I will message you when done.", HOME)
    if a == "send":
        cid = int(p[1])
        ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
        if not ch:
            return "Channel not found."
        threading.Thread(target=refresh_and_offer, args=(uid, cid, chat), daemon=True).start()
        return show(cq, "🔄 <b>Reading join requests...</b>\nThis takes a few seconds.", HOME)
    if a == "snd":
        cid, n = int(p[1]), int(p[2])
        ch = db.one("SELECT * FROM channels WHERE chat_id=? AND owner_id=?", (cid, uid))
        if not ch:
            return "Channel not found."
        threading.Thread(target=bulk_send, args=(uid, cid, n, chat), daemon=True).start()
        return show(cq, f"📨 <b>Sending DMs...</b>\nUp to <b>{n}</b> requests. I will report when done.", HOME)
    if a in ("setmsg", "setauto"):
        STATE[uid] = (a, None)
        cur = user(uid)["welcome" if a == "setmsg" else "autoreply"]
        extra = "\nUse {name} and {channel} in the text." if a == "setmsg" else ""
        rows = [[btn("🗑 Remove", "delauto", "danger")]] if a == "setauto" and cur else []
        return show(cq, f"{'✉️ <b>Set Message</b>' if a == 'setmsg' else '💬 <b>Set Auto Reply</b>'}\n\nSend me the new text now.{extra}\n\n"
                        f"Current:\n{esc(cur) if cur else (esc(DEFAULT_WELCOME) if a == 'setmsg' else 'none')}", rows + HOME)
    if a == "delauto":
        db.run("UPDATE users SET autoreply=NULL WHERE id=?", (uid,))
        return show(cq, "🗑 Auto reply removed.", HOME)
    if a == "preview":
        text = (user(uid)["welcome"] or DEFAULT_WELCOME).replace("{name}", cq["from"].get("first_name", "there")).replace("{channel}", "Your Channel")
        api("sendMessage", chat_id=chat, text=text)
        return "Preview sent below."
    if a == "stats":
        r = user(uid)
        return show(cq, f"📊 <b>My Stats</b>\n\n📢 Channels: <b>{len(channels_of(uid))}</b>\n✅ DMs sent: <b>{r['sent']}</b>\n"
                        f"❌ DMs failed: <b>{r['failed']}</b>\n🎯 Accepted: <b>{r['accepted']}</b>\n{plan_line(r)}", HOME)
    if a == "acct":
        r = user(uid)
        refs = db.one("SELECT COUNT(*) c FROM users WHERE referred_by=?", (uid,))["c"]
        return show(cq, f"👤 <b>My Account</b>\n\n🆔 <code>{uid}</code>\n📅 Joined: {when(r['joined'])}\n{plan_line(r)}\n"
                        f"🎁 Bonus credits: <b>{r['bonus']}</b>\n🔗 Referrals: <b>{refs}</b>", HOME)
    if a == "refer":
        link = f"https://t.me/{BOT_USERNAME}?start=ref_{uid}"
        return show(cq, f"🔗 <b>Refer & Earn</b>\n\nShare your link. For every new user you get <b>+{REF_BONUS}</b> bonus credits.\n\n<code>{link}</code>", HOME)
    if a == "redeem":
        STATE[uid] = ("redeem", None)
        return show(cq, "🎁 <b>Redeem Code</b>\n\nSend your code now.", HOME)
    if a == "vip":
        rows = [[btn(f"👑 {lbl} • ₹{amt}", f"plan|{d}", "success")] for d, (lbl, amt) in PLANS.items()]
        return show(cq, f"👑 <b>Go VIP Premium</b>\n\n{plan_line(user(uid))}\n\n✨ Unlimited join request DMs\n💎 Choose a plan 👇", rows + HOME)
    if a == "plan":
        d = int(p[1])
        if d not in PLANS:
            return "Unknown plan."
        lbl, amt = PLANS[d]
        return show(cq, f"👑 <b>{lbl} • ₹{amt}</b>\n\nHow do you want to verify the payment?\n\n"
                        "⚡ <b>Auto verify</b>: send your UTR and I check the payment myself.\n"
                        "🧾 <b>Manual verify</b>: an admin checks and approves it.",
                    [[btn("⚡ Auto Verify", f"pay|{d}|auto", "success"), btn("🧾 Manual Verify", f"pay|{d}|manual", "primary")],
                     [btn("◀️ Back", "vip", "primary")]])
    if a == "pay":
        d, mode = int(p[1]), p[2]
        if d not in PLANS or mode not in ("auto", "manual"):
            return "Unknown plan."
        if not UPI_ID:
            return "Payments are not set up yet."
        oid = secrets.token_hex(3).upper()
        db.run("INSERT INTO orders(id,user_id,days,amount,mode,status,created) VALUES(?,?,?,?,?,'awaiting',?)",
               (oid, uid, d, PLANS[d][1], mode, now()))
        send_qr(chat, order(oid))
        return None
    if a == "paid":
        o = order(p[1])
        if not o or o["user_id"] != uid or o["status"] not in ("awaiting", "review", "verifying"):
            return "This order is closed."
        STATE[uid] = ("utr", o["id"])
        return send(chat, "🔖 Send your <b>12-digit UTR / UPI reference number</b> now" + (" (or a payment screenshot)." if o["mode"] == "manual" else "."))
    if a == "cancel":
        db.run("UPDATE orders SET status='cancelled' WHERE id=? AND user_id=? AND status='awaiting'", (p[1], uid))
        STATE.pop(uid, None)
        return show(cq, "❌ Order cancelled.", HOME) if m.get("text") else api("deleteMessage", chat_id=chat, message_id=m["message_id"]) and None
    # ----- admin -----
    err = need_admin(uid)
    if a in ("adm", "adm_stats", "adm_pend", "ap", "rj", "adm_give", "gv", "adm_rm", "adm_code", "mk", "adm_bcast", "bc_ok", "adm_ban"):
        if err:
            return err
    if a == "adm":
        STATE.pop(uid, None)
        return show(cq, *admin_menu())
    if a == "adm_stats":
        c = lambda sql: db.one(sql)[0]
        return show(cq, "📊 <b>Bot Stats</b>\n\n"
                        f"👥 Users: <b>{c('SELECT COUNT(*) FROM users')}</b>\n"
                        f"👑 Premium now: <b>{db.one('SELECT COUNT(*) FROM users WHERE premium_until>?', (now(),))[0]}</b>\n"
                        f"📢 Channels: <b>{c('SELECT COUNT(*) FROM channels')}</b>\n"
                        f"✅ DMs sent: <b>{c('SELECT COALESCE(SUM(sent),0) FROM users')}</b>\n"
                        f"💰 Revenue: <b>₹{c('SELECT COALESCE(SUM(amount),0) FROM orders WHERE status=' + chr(39) + 'approved' + chr(39))}</b>\n"
                        f"⏳ Waiting payments: <b>{c('SELECT COUNT(*) FROM orders WHERE status IN (' + chr(39) + 'review' + chr(39) + ',' + chr(39) + 'verifying' + chr(39) + ')')}</b>",
                    [[btn("◀️ Back", "adm", "primary")]])
    if a == "adm_pend":
        rows = db.q("SELECT * FROM orders WHERE status IN ('review','verifying') ORDER BY created LIMIT 10")
        if not rows:
            return show(cq, "💳 No payments waiting.", [[btn("◀️ Back", "adm", "primary")]])
        show(cq, f"💳 <b>{len(rows)} payment(s) waiting</b>", [[btn("◀️ Back", "adm", "primary")]])
        for o in rows:
            send(chat, *admin_card(o, o["note"] or ""))
        return None
    if a in ("ap", "rj"):
        o = order(p[1])
        if not o:
            return "Order not found."
        if a == "ap":
            if not approve(o["id"], f"admin {uid}"):
                return "Already approved."
            done = "✅ Approved"
        else:
            if o["status"] == "approved":
                return "Already approved."
            db.run("UPDATE orders SET status='rejected' WHERE id=?", (o["id"],))
            send(o["user_id"], "❌ <b>Your payment could not be verified.</b>\nIf you paid, contact support with your UTR.", HOME)
            done = "❌ Rejected"
        try:
            api("editMessageReplyMarkup", chat_id=chat, message_id=m["message_id"], reply_markup={"inline_keyboard": []})
        except Exception:
            pass
        return done
    if a in ("adm_give", "adm_rm", "adm_ban"):
        STATE[uid] = (a, None)
        return show(cq, "Send the user ID now.", [[btn("◀️ Back", "adm", "primary")]])
    if a == "gv":
        target, d = int(p[1]), int(p[2])
        until = grant(target, d)
        send(target, f"🎁 <b>An admin gave you premium!</b>\n👑 Active until {when(until)}", HOME)
        return show(cq, f"✅ Premium given to <code>{target}</code> until {when(until)}.", [[btn("🛠 Admin Panel", "adm", "danger")]])
    if a == "adm_code":
        return show(cq, "🎁 <b>Create Redeem Code</b>\nHow many days of premium?",
                    [[btn(lbl, f"mk|{d}", "success")] for d, (lbl, _) in PLANS.items()] + [[btn("◀️ Back", "adm", "primary")]])
    if a == "mk":
        code = secrets.token_hex(4).upper()
        db.run("INSERT INTO codes(code,days) VALUES(?,?)", (code, int(p[1])))
        return show(cq, f"🎁 Code for {p[1]} day(s):\n\n<code>{code}</code>\n\nOne use only.", [[btn("🎁 Another", "adm_code", "success")], [btn("◀️ Back", "adm", "primary")]])
    if a == "adm_bcast":
        STATE[uid] = ("adm_bcast", None)
        return show(cq, "📣 Send the broadcast text now.", [[btn("◀️ Back", "adm", "primary")]])
    if a == "bc_ok":
        st = STATE.pop(uid, None)
        if not st or st[0] != "bc_ready":
            return "Nothing to send."
        threading.Thread(target=broadcast, args=(st[1], chat), daemon=True).start()
        return show(cq, "📣 Sending... I will report when done.", [[btn("◀️ Back", "adm", "primary")]])
    return None


def broadcast(text, admin_chat):
    ok = bad = 0
    for r in db.q("SELECT id FROM users WHERE banned=0"):
        if api("sendMessage", chat_id=r["id"], text=text):
            ok += 1
        else:
            bad += 1
        time.sleep(0.05)
    send(admin_chat, f"📣 <b>Broadcast finished</b>\n✅ Delivered: {ok}\n❌ Failed: {bad}")


# ===================== updates, server, startup =====================

def handle_update(u):
    if u.get("message"):
        on_message(u["message"])
    elif u.get("callback_query"):
        on_callback(u["callback_query"])
    elif u.get("chat_join_request"):
        on_join_request(u["chat_join_request"])
    elif u.get("my_chat_member"):
        on_my_chat_member(u["my_chat_member"])


UPDATES = queue.Queue(maxsize=5000)


def worker():
    while True:
        u = UPDATES.get()
        try:
            handle_update(u)
        except Exception:
            log.exception("update failed")


def make_handler(secret):
    class H(BaseHTTPRequestHandler):
        timeout = 15

        def reply(self, code, body=b""):
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            self.reply(200, b"Bot is running")
        do_HEAD = do_GET

        def do_POST(self):
            given = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if self.path != "/webhook" or not hmac.compare_digest(given.encode(), secret.encode()):
                return self.reply(403)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= 1_000_000:
                    return self.reply(400)
                UPDATES.put_nowait(json.loads(self.rfile.read(n)))
            except ValueError:
                return self.reply(400)
            except queue.Full:
                return self.reply(503)
            self.reply(200)

        def log_message(self, *a):
            pass
    return H


def main():
    global BASE, BOT_USERNAME
    token = os.environ.get("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set the BOT_TOKEN environment variable.")
    if not ADMINS:
        log.warning("ADMIN_ID is not set: nobody can open the admin panel")
    if not UPI_ID:
        log.warning("UPI_ID is not set: payments are disabled")
    BASE = f"https://api.telegram.org/bot{token}/"
    me = api("getMe")
    if not me:
        raise SystemExit("getMe failed: check BOT_TOKEN.")
    BOT_USERNAME = me["username"]
    db.init(DB_PATH)
    load_emoji()
    api("setMyCommands", commands=[{"command": "start", "description": "Open the main menu"},
                                   {"command": "menu", "description": "Main menu"}])
    allowed = ["message", "callback_query", "chat_join_request", "my_chat_member"]
    threading.Thread(target=worker, daemon=True).start()
    url = (os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if url:
        secret = hashlib.sha256(("hook:" + token).encode()).hexdigest()
        server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), make_handler(secret))
        if not api("setWebhook", url=url + "/webhook", secret_token=secret, allowed_updates=allowed):
            raise SystemExit("setWebhook failed.")
        log.info("@%s running with webhook", BOT_USERNAME)
        server.serve_forever()
    else:
        api("deleteWebhook")
        log.info("@%s running with polling", BOT_USERNAME)
        offset = None
        while True:
            try:
                r = SESSION.post(BASE + "getUpdates", json={"timeout": 30, "offset": offset, "allowed_updates": allowed}, timeout=40).json()
                ups = r.get("result") if r.get("ok") else None
            except (requests.RequestException, ValueError):
                ups = None
            if ups is None:
                time.sleep(3)
                continue
            for u in ups:
                offset = u["update_id"] + 1
                UPDATES.put(u)


if __name__ == "__main__":
    main()
