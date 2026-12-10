import html
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

import db
import mailcheck
from qr import png as qr_png

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

# ===================== ENVIRONMENT VARIABLES =====================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMINS = {int(x) for x in re.findall(r"\d+", os.environ.get("ADMIN_ID", ""))}
UPI_ID = os.environ.get("UPI_ID", "").strip()
UPI_NAME = os.environ.get("UPI_NAME", "FamPay Premium").strip()
DB_PATH = os.environ.get("DB_PATH", "bot.db")
PORT = int(os.environ.get("PORT", "10000"))

API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
IST = timezone(timedelta(hours=5, minutes=30))

# Pricing Plans: plan_key -> (label, days, rupees)
PLANS = {
    "1d": ("⚡ 1 Day Pass", 1, 15),
    "2d": ("🔥 2 Days Pass", 2, 20),
    "7d": ("💎 1 Week Pass", 7, 50),
    "30d": ("👑 1 Month VIP", 30, 100),
}

STATE = {}
STATE_LOCK = threading.Lock()

def set_state(uid, step, **data):
    with STATE_LOCK:
        STATE[uid] = {"step": step, "data": data}

def get_state(uid):
    with STATE_LOCK:
        return STATE.get(uid)

def clear_state(uid):
    with STATE_LOCK:
        STATE.pop(uid, None)

# ===================== HEALTH SERVER FOR RENDER =====================
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")
    def log_message(self, format, *args):
        return

def start_health_server():
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        log.info("Health server listening on port %s", PORT)
    except Exception as e:
        log.warning("Health server skipped: %s", e)

# ===================== TELEGRAM API HELPERS =====================
def api(method, payload=None, files=None):
    try:
        if files:
            r = requests.post(f"{API_BASE}/{method}", data=payload or {}, files=files, timeout=25)
        else:
            r = requests.post(f"{API_BASE}/{method}", json=payload or {}, timeout=25)
        return r.json()
    except Exception as e:
        log.error("API %s error: %s", method, e)
        return {"ok": False, "description": str(e)}

def send_msg(chat_id, text, kb=None, parse_mode="HTML"):
    p = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return api("sendMessage", p)

def edit_msg(chat_id, msg_id, text, kb=None, parse_mode="HTML"):
    p = {"chat_id": chat_id, "message_id": msg_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True}
    if kb:
        p["reply_markup"] = {"inline_keyboard": kb}
    return api("editMessageText", p)

def answer_cb(cb_id, text="", alert=False):
    api("answerCallbackQuery", {"callback_query_id": cb_id, "text": text, "show_alert": alert})

def fmt_dt(ts):
    if not ts or ts <= int(time.time()):
        return "Free Tier"
    return datetime.fromtimestamp(ts, IST).strftime("%d %b %Y, %I:%M %p IST")

# ===================== MAIN MENUS & UI =====================
def main_menu_kb(uid):
    rows = [
        [
            {"text": "📢 My Channels", "callback_data": "channels"},
            {"text": "✉️ Set Welcome DM", "callback_data": "set_welcome"},
        ],
        [
            {"text": "⏳ Pending Requests", "callback_data": "pending_list"},
            {"text": "💳 Credits & Status", "callback_data": "status"},
        ],
        [
            {"text": "💎 Buy Premium", "callback_data": "buy_menu"},
            {"text": "📖 How To Setup", "callback_data": "help"},
        ],
    ]
    if uid in ADMINS:
        rows.append([{"text": "🛡️ Admin Control Panel", "callback_data": "admin_panel"}])
    return rows

def main_menu_text(u):
    prem = db.is_premium(u["id"])
    badge = "👑 <b>VIP PREMIUM</b> (Unlimited DMs)" if prem else f"🆓 <b>FREE TIER</b> ({u['credits']}/100 weekly credits)"
    exp = f"\n⏳ <b>Expires:</b> <code>{fmt_dt(u['premium_until'])}</code>" if prem else f"\n🔄 <b>Weekly Reset:</b> <code>{fmt_dt(u['credits_reset'])}</code>"
    ch_count = db.q("SELECT COUNT(*) c FROM channels WHERE owner_id=?", (u["id"],), one=True)["c"]
    pend_count = db.q(
        "SELECT COUNT(*) c FROM pending p JOIN channels c ON p.chat_id=c.chat_id WHERE c.owner_id=? AND p.status='pending'",
        (u["id"],), one=True
    )["c"]
    return (
        f"✨ <b>TELEGRAM JOIN-REQUEST DM GATEWAY</b> ✨\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 <b>User:</b> {html.escape(u['name'] or 'User')} (<code>{u['id']}</code>)\n"
        f"🏅 <b>Plan:</b> {badge}{exp}\n"
        f"📡 <b>Connected Channels:</b> <code>{ch_count}</code>\n"
        f"⏳ <b>Pending Requests:</b> <code>{pend_count}</code>\n"
        f"📨 <b>DMs Sent (Without Accepting):</b> <code>{u['sent']}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Add this bot as Admin to your Channel/Group with 'Invite Users' permission. When users request to join, the bot messages them instantly while keeping their request pending!</i>"
    )

# ===================== PAYMENT & UPI QR FLOW =====================
def buy_menu_kb():
    return [
        [
            {"text": "⚡ 1 Day — ₹15", "callback_data": "plan:1d"},
            {"text": "🔥 2 Days — ₹20", "callback_data": "plan:2d"},
        ],
        [
            {"text": "💎 1 Week — ₹50", "callback_data": "plan:7d"},
            {"text": "👑 1 Month — ₹100", "callback_data": "plan:30d"},
        ],
        [{"text": "🔙 Back to Menu", "callback_data": "home"}],
    ]

def send_upi_qr(chat_id, user_id, plan_key):
    if not UPI_ID:
        send_msg(chat_id, "⚠️ Admin has not configured <code>UPI_ID</code> yet.")
        return
    label, days, amount = PLANS[plan_key]
    order_id = "ORD" + secrets.token_hex(4).upper()
    now = int(time.time())
    db.q(
        "INSERT INTO orders(id, user_id, days, amount, mode, status, created) VALUES(?,?,?,?, 'pending', 'awaiting_pay', ?)",
        (order_id, user_id, days, amount, now),
    )

    upi_uri = f"upi://pay?pa={UPI_ID}&pn={UPI_NAME}&am={amount}&cu=INR&tn={order_id}"
    qr_bytes = qr_png(upi_uri, scale=8, border=4)

    caption = (
        f"💎 <b>{label} — ₹{amount}</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Order ID:</b> <code>{order_id}</code>\n"
        f"🏦 <b>UPI ID:</b> <code>{html.escape(UPI_ID)}</code>\n"
        f"💰 <b>Exact Amount:</b> <code>₹{amount}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"1️⃣ Scan this QR with <b>FamPay / GPay / PhonePe / Paytm</b>.\n"
        f"2️⃣ Pay exact <b>₹{amount}</b>.\n"
        f"3️⃣ Choose your verification method below:"
    )
    kb = [
        [{"text": "⚡ Auto Verify (Enter 12-Digit UTR)", "callback_data": f"verify_auto:{order_id}"}],
        [{"text": "📸 Manual Verify (Send Screenshot)", "callback_data": f"verify_manual:{order_id}"}],
        [{"text": "❌ Cancel Order", "callback_data": "home"}],
    ]
    api(
        "sendPhoto",
        {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML", "reply_markup": json.dumps({"inline_keyboard": kb})},
        files={"photo": ("upi_qr.png", qr_bytes, "image/png")},
    )

def notify_admins_order(order, extra_text=""):
    u = db.ensure_user(order["user_id"])
    text = (
        f"🔔 <b>NEW PAYMENT VERIFICATION REQUEST</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 <b>Order:</b> <code>{order['id']}</code>\n"
        f"👤 <b>User:</b> {html.escape(u['name'])} (<code>{u['id']}</code>)\n"
        f"📦 <b>Plan:</b> {order['days']} Day(s) — <b>₹{order['amount']}</b>\n"
        f"⚙️ <b>Mode:</b> <code>{order['mode'].upper()}</code>\n"
        f"🔢 <b>UTR:</b> <code>{order['utr'] or 'N/A'}</code>\n"
        f"{extra_text}"
    )
    kb = [
        [
            {"text": "✅ Approve & Give Premium", "callback_data": f"adm_approve:{order['id']}"},
            {"text": "❌ Reject", "callback_data": f"adm_reject:{order['id']}"},
        ]
    ]
    for adm in ADMINS:
        if order["proof_file_id"]:
            api(
                "sendPhoto",
                {"chat_id": adm, "photo": order["proof_file_id"], "caption": text, "parse_mode": "HTML", "reply_markup": json.dumps({"inline_keyboard": kb})},
            )
        else:
            send_msg(adm, text, kb=kb)

# ===================== ADMIN CONTROL PANEL =====================
def admin_panel_text():
    total_u = db.q("SELECT COUNT(*) c FROM users", one=True)["c"]
    prem_u = db.q("SELECT COUNT(*) c FROM users WHERE premium_until > ?", (int(time.time()),), one=True)["c"]
    pend_o = db.q("SELECT COUNT(*) c FROM orders WHERE status='pending_review'", one=True)["c"]
    rev = db.q("SELECT COALESCE(SUM(amount),0) s FROM orders WHERE status='approved'", one=True)["s"]
    return (
        f"🛡️ <b>ADMIN CONTROL PANEL</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👥 <b>Total Users:</b> <code>{total_u}</code>\n"
        f"👑 <b>Active Premium Users:</b> <code>{prem_u}</code>\n"
        f"⏳ <b>Orders Awaiting Review:</b> <code>{pend_o}</code>\n"
        f"💰 <b>Total Approved Revenue:</b> <code>₹{rev}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Use the buttons below to gift free premium by User ID, review pending payments, or manage users.</i>"
    )

def admin_panel_kb():
    return [
        [{"text": "🎁 Gift Free Premium (By User ID)", "callback_data": "adm_gift_start"}],
        [{"text": "🚫 Revoke Premium (By User ID)", "callback_data": "adm_revoke_start"}],
        [{"text": "📋 Pending Payment Orders", "callback_data": "adm_orders"}],
        [{"text": "📢 Broadcast to All Users", "callback_data": "adm_broadcast"}],
        [{"text": "🔙 Back to Main Menu", "callback_data": "home"}],
    ]

# ===================== JOIN REQUEST GATEWAY HANDLER =====================
def handle_join_request(jr):
    chat = jr["chat"]
    user = jr["from"]
    chat_id = chat["id"]
    uid = user["id"]
    user_chat_id = jr.get("user_chat_id", uid)
    now = int(time.time())

    db.q(
        "INSERT OR REPLACE INTO pending(chat_id, user_id, user_chat_id, ts, status) VALUES(?,?,?,?,'pending')",
        (chat_id, uid, user_chat_id, now),
    )

    ch = db.q("SELECT * FROM channels WHERE chat_id=?", (chat_id,), one=True)
    if not ch or not ch["dm_on"]:
        return

    owner = db.ensure_user(ch["owner_id"])
    prem = db.is_premium(owner["id"])

    if not prem and (owner["credits"] or 0) <= 0:
        log.info("Owner %s out of weekly credits; skipping DM for %s", owner["id"], uid)
        return

    welcome_text = owner["welcome"] or (
        f"👋 Hello <b>{html.escape(user.get('first_name', 'there'))}</b>!\n\n"
        f"We received your join request for <b>{html.escape(chat.get('title', 'our channel'))}</b>.\n"
        f"Your request is currently in the queue. Stay tuned!"
    )

    res = send_msg(user_chat_id, welcome_text)
    if res.get("ok"):
        if not prem:
            db.q("UPDATE users SET credits = MAX(0, credits - 1), sent = sent + 1 WHERE id=?", (owner["id"],))
        else:
            db.q("UPDATE users SET sent = sent + 1 WHERE id=?", (owner["id"],))
    else:
        db.q("UPDATE users SET failed = failed + 1 WHERE id=?", (owner["id"],))

    if ch["auto_accept"]:
        acc = api("approveChatJoinRequest", {"chat_id": chat_id, "user_id": uid})
        if acc.get("ok"):
            db.q("UPDATE pending SET status='approved' WHERE chat_id=? AND user_id=?", (chat_id, uid))
            db.q("UPDATE users SET accepted = accepted + 1 WHERE id=?", (owner["id"],))

def handle_my_chat_member(upd):
    chat = upd["chat"]
    actor = upd["from"]
    new_status = upd["new_chat_member"]["status"]
    chat_id = chat["id"]
    if new_status in ("administrator", "member"):
        db.ensure_user(actor["id"], actor.get("first_name", ""), actor.get("username", ""))
        db.q(
            "INSERT OR REPLACE INTO channels(chat_id, title, owner_id, dm_on, auto_accept, added) VALUES(?,?,?,1,0,?)",
            (chat_id, chat.get("title", "Channel"), actor["id"], int(time.time())),
        )
        send_msg(
            actor["id"],
            f"✅ <b>Channel Connected!</b>\n\n"
            f"📡 <b>Channel:</b> {html.escape(chat.get('title', 'Channel'))}\n"
            f"🆔 <b>ID:</b> <code>{chat_id}</code>\n\n"
            f"<i>All new join requests will now receive your Welcome DM automatically without accepting their request!</i>",
        )
    elif new_status in ("left", "kicked"):
        db.q("DELETE FROM channels WHERE chat_id=?", (chat_id,))

# ===================== CALLBACK & MESSAGE ROUTER =====================
def handle_callback(cb):
    cb_id = cb["id"]
    uid = cb["from"]["id"]
    chat_id = cb["message"]["chat"]["id"]
    msg_id = cb["message"]["message_id"]
    data = cb.get("data", "")
    u = db.ensure_user(uid, cb["from"].get("first_name", ""), cb["from"].get("username", ""))

    if data == "home":
        clear_state(uid)
        answer_cb(cb_id)
        edit_msg(chat_id, msg_id, main_menu_text(u), main_menu_kb(uid))

    elif data == "buy_menu":
        answer_cb(cb_id)
        text = (
            "💎 <b>UPGRADE TO VIP PREMIUM</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "🚀 <b>Unlock Unlimited Join-Request DMs</b> (no 100/week cap)\n"
            "⚡ <b>Instant FamPay / UPI Auto-Verification</b>\n"
            "📸 <b>Manual Screenshot Fallback Support</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Select a duration below to generate your UPI QR Code:"
        )
        edit_msg(chat_id, msg_id, text, buy_menu_kb())

    elif data.startswith("plan:"):
        plan_key = data.split(":", 1)[1]
        if plan_key in PLANS:
            answer_cb(cb_id, "Generating UPI QR Code...")
            send_upi_qr(chat_id, uid, plan_key)

    elif data.startswith("verify_auto:"):
        order_id = data.split(":", 1)[1]
        order = db.q("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, uid), one=True)
        if not order:
            answer_cb(cb_id, "Order not found.", alert=True)
            return
        db.q("UPDATE orders SET mode='auto' WHERE id=?", (order_id,))
        set_state(uid, "await_utr", order_id=order_id)
        answer_cb(cb_id)
        send_msg(
            chat_id,
            f"⚡ <b>AUTO UTR VERIFICATION ({order_id})</b>\n\n"
            f"Please reply with your <b>12-digit UPI / FamPay UTR Reference Number</b> (e.g., <code>434512345678</code>).\n\n"
            f"<i>The bot will instantly check your payment in Gmail and activate your VIP Premium!</i>",
        )

    elif data.startswith("verify_manual:"):
        order_id = data.split(":", 1)[1]
        order = db.q("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, uid), one=True)
        if not order:
            answer_cb(cb_id, "Order not found.", alert=True)
            return
        db.q("UPDATE orders SET mode='manual' WHERE id=?", (order_id,))
        set_state(uid, "await_proof", order_id=order_id)
        answer_cb(cb_id)
        send_msg(
            chat_id,
            f"📸 <b>MANUAL PAYMENT VERIFICATION ({order_id})</b>\n\n"
            f"Please send your <b>Payment Screenshot</b> (or type your UTR number) right now.\n"
            f"<i>An Admin will review and activate your Premium shortly.</i>",
        )

    elif data == "set_welcome":
        set_state(uid, "await_welcome")
        answer_cb(cb_id)
        send_msg(
            chat_id,
            "✉️ <b>SET CUSTOM WELCOME DM</b>\n\n"
            "Send the message you want users to receive when they request to join your channel.\n"
            "<i>Tip: Supports HTML formatting like &lt;b&gt;bold&lt;/b&gt; and links!</i>",
        )

    elif data == "channels":
        answer_cb(cb_id)
        chs = db.q("SELECT * FROM channels WHERE owner_id=?", (uid,))
        if not chs:
            edit_msg(
                chat_id, msg_id,
                "📢 <b>NO CHANNELS CONNECTED</b>\n\nAdd this bot as an <b>Admin</b> to your Telegram Channel/Group (with <i>Invite Users</i> permission) and enable <b>Approve New Members</b> in your channel settings.",
                [[{"text": "🔙 Back", "callback_data": "home"}]],
            )
            return
        lines = ["📢 <b>YOUR CONNECTED CHANNELS</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb = []
        for c in chs:
            dm_txt = "ON ✅" if c["dm_on"] else "OFF ❌"
            acc_txt = "Auto-Accept ON" if c["auto_accept"] else "Keep Pending ⏳"
            lines.append(f"• <b>{html.escape(c['title'])}</b> — DM: {dm_txt} | {acc_txt}")
            kb.append([
                {"text": f"DM: {dm_txt}", "callback_data": f"tog_dm:{c['chat_id']}"},
                {"text": acc_txt, "callback_data": f"tog_acc:{c['chat_id']}"},
            ])
        kb.append([{"text": "🔙 Back", "callback_data": "home"}])
        edit_msg(chat_id, msg_id, "\n".join(lines), kb)

    elif data.startswith("tog_dm:"):
        cid = int(data.split(":", 1)[1])
        db.q("UPDATE channels SET dm_on = 1 - dm_on WHERE chat_id=? AND owner_id=?", (cid, uid))
        answer_cb(cb_id, "Updated DM setting!")
        cb["data"] = "channels"
        handle_callback(cb)

    elif data.startswith("tog_acc:"):
        cid = int(data.split(":", 1)[1])
        db.q("UPDATE channels SET auto_accept = 1 - auto_accept WHERE chat_id=? AND owner_id=?", (cid, uid))
        answer_cb(cb_id, "Updated Join Request mode!")
        cb["data"] = "channels"
        handle_callback(cb)

    elif data == "pending_list":
        answer_cb(cb_id)
        rows = db.q(
            "SELECT p.*, c.title FROM pending p JOIN channels c ON p.chat_id=c.chat_id WHERE c.owner_id=? AND p.status='pending' ORDER BY p.ts DESC LIMIT 15",
            (uid,),
        )
        if not rows:
            edit_msg(chat_id, msg_id, "⏳ <b>No pending join requests right now.</b>", [[{"text": "🔙 Back", "callback_data": "home"}]])
            return
        lines = ["⏳ <b>RECENT PENDING REQUESTS (NOT ACCEPTED)</b>\n━━━━━━━━━━━━━━━━━━━━"]
        kb = []
        for r in rows:
            lines.append(f"• User <code>{r['user_id']}</code> in <b>{html.escape(r['title'])}</b>")
            kb.append([{"text": f"✅ Accept {r['user_id']}", "callback_data": f"acc_one:{r['chat_id']}:{r['user_id']}"}])
        kb.append([{"text": "✅ Accept ALL Pending", "callback_data": "acc_all"}])
        kb.append([{"text": "🔙 Back", "callback_data": "home"}])
        edit_msg(chat_id, msg_id, "\n".join(lines), kb)

    elif data.startswith("acc_one:"):
        _, cid, target_uid = data.split(":")
        res = api("approveChatJoinRequest", {"chat_id": int(cid), "user_id": int(target_uid)})
        if res.get("ok"):
            db.q("UPDATE pending SET status='approved' WHERE chat_id=? AND user_id=?", (int(cid), int(target_uid)))
            db.q("UPDATE users SET accepted = accepted + 1 WHERE id=?", (uid,))
            answer_cb(cb_id, "Request accepted!")
        else:
            answer_cb(cb_id, f"Failed: {res.get('description')}", alert=True)
        cb["data"] = "pending_list"
        handle_callback(cb)

    elif data == "acc_all":
        rows = db.q(
            "SELECT p.* FROM pending p JOIN channels c ON p.chat_id=c.chat_id WHERE c.owner_id=? AND p.status='pending'",
            (uid,),
        )
        ok_cnt = 0
        for r in rows:
            if api("approveChatJoinRequest", {"chat_id": r["chat_id"], "user_id": r["user_id"]}).get("ok"):
                db.q("UPDATE pending SET status='approved' WHERE chat_id=? AND user_id=?", (r["chat_id"], r["user_id"]))
                ok_cnt += 1
        db.q("UPDATE users SET accepted = accepted + ? WHERE id=?", (ok_cnt, uid))
        answer_cb(cb_id, f"Accepted {ok_cnt} pending requests!", alert=True)
        cb["data"] = "pending_list"
        handle_callback(cb)

    elif data == "status":
        answer_cb(cb_id)
        edit_msg(chat_id, msg_id, main_menu_text(u), [[{"text": "💎 Upgrade to Premium", "callback_data": "buy_menu"}], [{"text": "🔙 Back", "callback_data": "home"}]])

    elif data == "help":
        answer_cb(cb_id)
        txt = (
            "📖 <b>HOW THIS BOT WORKS</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "1️⃣ Open your Telegram Channel/Group Settings → <b>Administrators</b> → Add this bot with <b>Invite Users via Link</b> permission.\n"
            "2️⃣ Enable <b>Approve New Members</b> on your invite link.\n"
            "3️⃣ Tap <b>Set Welcome DM</b> in this bot to customize your message.\n"
            "4️⃣ Whenever anyone requests to join, the bot sends them your DM immediately <b>without accepting their join request</b>!\n"
            "5️⃣ Free users get <b>100 request DMs every week</b>. Upgrade to Premium for unlimited DMs."
        )
        edit_msg(chat_id, msg_id, txt, [[{"text": "🔙 Back", "callback_data": "home"}]])

    # ===================== ADMIN CALLBACKS =====================
    elif data == "admin_panel" and uid in ADMINS:
        clear_state(uid)
        answer_cb(cb_id)
        edit_msg(chat_id, msg_id, admin_panel_text(), admin_panel_kb())

    elif data == "adm_gift_start" and uid in ADMINS:
        set_state(uid, "adm_gift_uid")
        answer_cb(cb_id)
        send_msg(
            chat_id,
            "🎁 <b>GIFT FREE PREMIUM BY USER ID</b>\n\n"
            "Enter the target user's <b>Telegram User ID</b> (numbers only, e.g., <code>123456789</code>):",
        )

    elif data.startswith("adm_gift_days:") and uid in ADMINS:
        _, target_uid, days = data.split(":")
        target_uid, days = int(target_uid), int(days)
        until = db.grant_premium(target_uid, days)
        answer_cb(cb_id, f"Granted {days}d Premium to {target_uid}!", alert=True)
        send_msg(
            target_uid,
            f"🎁 <b>VIP PREMIUM ACTIVATED BY ADMIN!</b>\n\n"
            f"👑 You have been gifted <b>{days} Day(s)</b> of VIP Premium.\n"
            f"⏳ <b>Valid Until:</b> <code>{fmt_dt(until)}</code>",
        )
        edit_msg(chat_id, msg_id, f"✅ Successfully granted <b>{days} Day(s)</b> Premium to User <code>{target_uid}</code>.\nExpires: <code>{fmt_dt(until)}</code>", [[{"text": "🛡️ Back to Admin Panel", "callback_data": "admin_panel"}]])

    elif data == "adm_revoke_start" and uid in ADMINS:
        set_state(uid, "adm_revoke_uid")
        answer_cb(cb_id)
        send_msg(chat_id, "🚫 Send the <b>Telegram User ID</b> whose Premium you want to revoke:")

    elif data == "adm_orders" and uid in ADMINS:
        answer_cb(cb_id)
        orders = db.q("SELECT * FROM orders WHERE status='pending_review' ORDER BY created DESC LIMIT 10")
        if not orders:
            edit_msg(chat_id, msg_id, "✅ <b>No pending orders awaiting manual review.</b>", [[{"text": "🔙 Admin Panel", "callback_data": "admin_panel"}]])
            return
        for o in orders:
            notify_admins_order(dict(o))

    elif data.startswith("adm_approve:") and uid in ADMINS:
        order_id = data.split(":", 1)[1]
        order = db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True)
        if not order:
            answer_cb(cb_id, "Order not found.", alert=True)
            return
        if order["status"] == "approved":
            answer_cb(cb_id, "Already approved!", alert=True)
            return
        db.q("UPDATE orders SET status='approved' WHERE id=?", (order_id,))
        until = db.grant_premium(order["user_id"], order["days"])
        answer_cb(cb_id, "Order Approved & Premium Activated!", alert=True)
        send_msg(
            order["user_id"],
            f"✅ <b>PAYMENT APPROVED!</b>\n\n"
            f"🆔 <b>Order:</b> <code>{order_id}</code>\n"
            f"👑 <b>Plan:</b> {order['days']} Day(s) VIP Premium\n"
            f"⏳ <b>Valid Until:</b> <code>{fmt_dt(until)}</code>",
        )
        send_msg(chat_id, f"✅ Approved Order <code>{order_id}</code> for User <code>{order['user_id']}</code>.")

    elif data.startswith("adm_reject:") and uid in ADMINS:
        order_id = data.split(":", 1)[1]
        order = db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True)
        if order:
            db.q("UPDATE orders SET status='rejected' WHERE id=?", (order_id,))
            send_msg(order["user_id"], f"❌ Your payment verification for Order <code>{order_id}</code> was rejected by Admin. Contact support if this is a mistake.")
        answer_cb(cb_id, "Order Rejected.", alert=True)

    elif data == "adm_broadcast" and uid in ADMINS:
        set_state(uid, "adm_broadcast")
        answer_cb(cb_id)
        send_msg(chat_id, "📢 Send the message you want to broadcast to <b>ALL bot users</b>:")

def handle_message(msg):
    chat = msg["chat"]
    if chat["type"] != "private":
        return
    user = msg["from"]
    uid = user["id"]
    u = db.ensure_user(uid, user.get("first_name", ""), user.get("username", ""))
    text = (msg.get("text") or "").strip()

    if text.startswith("/start"):
        clear_state(uid)
        send_msg(uid, main_menu_text(u), main_menu_kb(uid))
        return

    if text.startswith("/admin") and uid in ADMINS:
        clear_state(uid)
        send_msg(uid, admin_panel_text(), admin_panel_kb())
        return

    st = get_state(uid)
    if not st:
        send_msg(uid, main_menu_text(u), main_menu_kb(uid))
        return

    step = st["step"]
    sdata = st["data"]

    if step == "await_welcome":
        if not text:
            send_msg(uid, "⚠️ Please send a text message for your Welcome DM.")
            return
        db.q("UPDATE users SET welcome=? WHERE id=?", (text, uid))
        clear_state(uid)
        send_msg(uid, "✅ <b>Welcome DM Saved!</b>\n\nPreview:\n" + text, main_menu_kb(uid))

    elif step == "await_utr":
        utr = re.sub(r"\D", "", text)
        if len(utr) < 10:
            send_msg(uid, "⚠️ Please enter a valid <b>12-digit UTR number</b>.")
            return

        used = db.q("SELECT id FROM orders WHERE utr=? AND status='approved'", (utr,), one=True)
        if used:
            send_msg(uid, "❌ This UTR number has already been used for an approved order.")
            return

        order_id = sdata["order_id"]
        order = db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True)
        if not order:
            clear_state(uid)
            return

        db.q("UPDATE orders SET utr=?, status='pending_review' WHERE id=?", (utr, order_id))
        clear_state(uid)
        send_msg(uid, f"⏳ <b>Checking FamPay Gmail Gateway for UTR <code>{utr}</code>...</b>")

        ok, reason = mailcheck.verify_fampay_utr(utr, order["amount"])
        if ok:
            db.q("UPDATE orders SET status='approved' WHERE id=?", (order_id,))
            until = db.grant_premium(uid, order["days"])
            send_msg(
                uid,
                f"🎉 <b>AUTO-VERIFICATION SUCCESSFUL!</b>\n\n"
                f"✅ {html.escape(reason)}\n"
                f"👑 <b>Plan:</b> {order['days']} Day(s) VIP Premium\n"
                f"⏳ <b>Valid Until:</b> <code>{fmt_dt(until)}</code>",
                main_menu_kb(uid),
            )
            for adm in ADMINS:
                send_msg(adm, f"💸 <b>Auto-Verified Payment!</b>\nUser <code>{uid}</code> paid <b>₹{order['amount']}</b> (UTR: <code>{utr}</code>) -> {order['days']}d Premium.")
        else:
            send_msg(
                uid,
                f"⚠️ <b>Auto-Check Pending:</b> {html.escape(reason)}\n\n"
                f"Don't worry! Your Order <code>{order_id}</code> and UTR <code>{utr}</code> have been sent to the <b>Admin</b> for instant manual approval.",
                main_menu_kb(uid),
            )
            updated_order = dict(db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True))
            notify_admins_order(updated_order, f"⚠️ <i>Auto-verify note: {html.escape(reason)}</i>")

    elif step == "await_proof":
        order_id = sdata["order_id"]
        photo_id = msg["photo"][-1]["file_id"] if msg.get("photo") else None
        utr_guess = re.sub(r"\D", "", text) if text else ""
        if not photo_id and len(utr_guess) < 6:
            send_msg(uid, "⚠️ Please send a <b>payment screenshot photo</b> or type your <b>UTR number</b>.")
            return
        db.q(
            "UPDATE orders SET status='pending_review', proof_file_id=?, utr=? WHERE id=?",
            (photo_id, utr_guess or None, order_id),
        )
        clear_state(uid)
        send_msg(
            uid,
            f"✅ <b>Proof Submitted for Order <code>{order_id}</code>!</b>\n"
            f"An Admin has been notified and will approve your VIP Premium shortly.",
            main_menu_kb(uid),
        )
        updated_order = dict(db.q("SELECT * FROM orders WHERE id=?", (order_id,), one=True))
        notify_admins_order(updated_order)

    elif step == "adm_gift_uid" and uid in ADMINS:
        if not text.isdigit():
            send_msg(uid, "⚠️ Please send a numeric <b>Telegram User ID</b>.")
            return
        target_uid = int(text)
        db.ensure_user(target_uid)
        clear_state(uid)
        kb = [
            [
                {"text": "⚡ 1 Day", "callback_data": f"adm_gift_days:{target_uid}:1"},
                {"text": "🔥 2 Days", "callback_data": f"adm_gift_days:{target_uid}:2"},
            ],
            [
                {"text": "💎 7 Days (1 Week)", "callback_data": f"adm_gift_days:{target_uid}:7"},
                {"text": "👑 30 Days (1 Month)", "callback_data": f"adm_gift_days:{target_uid}:30"},
            ],
            [{"text": "🌟 365 Days (1 Year)", "callback_data": f"adm_gift_days:{target_uid}:365"}],
            [{"text": "❌ Cancel", "callback_data": "admin_panel"}],
        ]
        send_msg(uid, f"🎁 Select free Premium duration to grant to User <code>{target_uid}</code>:", kb)

    elif step == "adm_revoke_uid" and uid in ADMINS:
        if not text.isdigit():
            send_msg(uid, "⚠️ Please send a numeric <b>Telegram User ID</b>.")
            return
        target_uid = int(text)
        db.revoke_premium(target_uid)
        clear_state(uid)
        send_msg(uid, f"🚫 Premium revoked for User <code>{target_uid}</code>.", admin_panel_kb())

    elif step == "adm_broadcast" and uid in ADMINS:
        if not text:
            send_msg(uid, "⚠️ Please send text to broadcast.")
            return
        clear_state(uid)
        users = db.q("SELECT id FROM users")
        sent_ok = 0
        for row in users:
            if send_msg(row["id"], f"📢 <b>ANNOUNCEMENT</b>\n\n{text}").get("ok"):
                sent_ok += 1
            time.sleep(0.04)
        send_msg(uid, f"✅ Broadcast sent to <b>{sent_ok}/{len(users)}</b> users.", admin_panel_kb())

# ===================== LONG-POLLING LOOP =====================
def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is missing!")
    db.init(DB_PATH)
    start_health_server()
    api("deleteWebhook", {"drop_pending_updates": False})
    log.info("Bot started! Admins: %s", ADMINS)

    offset = 0
    allowed = json.dumps(["message", "callback_query", "chat_join_request", "my_chat_member"])
    while True:
        try:
            r = requests.get(
                f"{API_BASE}/getUpdates",
                params={"offset": offset, "timeout": 30, "allowed_updates": allowed},
                timeout=35,
            ).json()
            for upd in r.get("result", []):
                offset = upd["update_id"] + 1
                if "chat_join_request" in upd:
                    threading.Thread(target=handle_join_request, args=(upd["chat_join_request"],), daemon=True).start()
                elif "my_chat_member" in upd:
                    threading.Thread(target=handle_my_chat_member, args=(upd["my_chat_member"],), daemon=True).start()
                elif "callback_query" in upd:
                    threading.Thread(target=handle_callback, args=(upd["callback_query"],), daemon=True).start()
                elif "message" in upd:
                    threading.Thread(target=handle_message, args=(upd["message"],), daemon=True).start()
        except Exception as e:
            log.error("Polling error: %s", e)
            time.sleep(3)

if __name__ == "__main__":
    main()
