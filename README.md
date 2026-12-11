# Join Request DM Bot

Sends a welcome DM to everyone who requests to join your channel (the request stays pending),
accepts pending requests on demand, free weekly credits, UPI premium, admin panel.

DMs are sent from **your own Telegram account** (logged in once through the bot), not from the
bot itself — a Bot API bot cannot open a chat with a user who has never started it.

## Environment variables (Render > Environment)
| Key | Needed | What |
|---|---|---|
| BOT_TOKEN | yes | token from @BotFather |
| ADMIN_ID | yes | your Telegram user ID (several allowed, comma separated) |
| API_ID | yes | from my.telegram.org > API development tools |
| API_HASH | yes | from my.telegram.org (same page) |
| UPI_ID | yes | UPI ID that receives payments |
| UPI_NAME | no | name shown in the UPI app |
| GMAIL_USER | for auto verify | Gmail that receives FamPay payment mails |
| GMAIL_APP_PASSWORD | for auto verify | Gmail app password (not your normal password) |
| FAMPAY_SENDER | recommended | part of FamPay's sender address, e.g. fampay. Only mails from it count |
| SUPPORT_URL, OWN_BOT_URL | no | extra menu buttons |
| DB_PATH | no | database file path (see below) |

## Render
Build `pip install -r requirements.txt`, start `python bot.py`.

## Add Account (user-account login)
`API_ID` and `API_HASH` are required for this. Get them at <https://my.telegram.org> >
API development tools (any app name works). Then in the bot:

1. Main Menu > **Add Account**
2. Send the phone number in international format, e.g. `+919876543210`
3. Telegram sends a login code **inside the Telegram app** of that account (not SMS)
4. Send the code with spaces, e.g. `1 2 3 4 5`
5. If the account has two-step verification, the bot asks for the 2FA password; otherwise it
   skips that step and the account is connected

The session string is stored in the `accounts` table. Join-request DMs are then sent from that
account. If no account is connected, the bot falls back to sending DMs as itself (the old
behaviour), which only works for users who have already started the bot.

Adding a channel is automatic: add the bot as an admin with the **Invite Users** permission and
it connects the channel itself. There is no separate "Add Channel" button.

> A session string is full access to that Telegram account. Keep the database private.

## Gmail auto verify
Gmail > Settings > Forwarding and POP/IMAP > Enable IMAP. Turn on 2-step verification, then
create an App Password (myaccount.google.com/apppasswords) and use it as GMAIL_APP_PASSWORD.

## Important: data on Render Free
Render Free wipes local files on every restart or redeploy, so users, accounts, premium and orders
stored in bot.db are lost. For real use attach a persistent disk (paid) and set DB_PATH to it,
e.g. /data/bot.db, or move to a host with a disk.
