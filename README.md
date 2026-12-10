# Telegram Join-Request DM Bot (with UPI QR, FamPay Gmail Auto-Verify & Admin Panel)

## Files Included
- `bot.py` — Main Telegram bot with Join-Request DM gateway, UPI QR payment menu, Admin Panel, and Render health server.
- `db.py` — SQLite database handler (users, weekly 100 free credits, premium expiry, orders, pending requests).
- `mailcheck.py` — FamPay / UPI Gmail IMAP UTR auto-verification gateway.
- `qr.py` — Pure-Python QR code generator for instant UPI QR images.
- `requirements.txt` — Python dependencies (`requests`, `pillow`).
- `.env.example` — Template of all environment variables.

## Deployment Commands (Render / Railway / VPS)
- **Build Command:** `pip install -r requirements.txt`
- **Start Command:** `python bot.py`
