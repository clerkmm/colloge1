# Join Request DM Bot

Sends a welcome DM to everyone who requests to join your channel (the request stays pending),
accepts pending requests on demand, free weekly credits, UPI premium, admin panel.

## Environment variables (Render > Environment)
| Key | Needed | What |
|---|---|---|
| BOT_TOKEN | yes | token from @BotFather |
| ADMIN_ID | yes | your Telegram user ID (several allowed, comma separated) |
| UPI_ID | yes | UPI ID that receives payments |
| UPI_NAME | no | name shown in the UPI app |
| GMAIL_USER | for auto verify | Gmail that receives FamPay payment mails |
| GMAIL_APP_PASSWORD | for auto verify | Gmail app password (not your normal password) |
| FAMPAY_SENDER | recommended | part of FamPay's sender address, e.g. fampay. Only mails from it count |
| SUPPORT_URL, OWN_BOT_URL | no | extra menu buttons |
| DB_PATH | no | database file path (see below) |

## Render
Build `pip install -r requirements.txt`, start `python bot.py`.

## Gmail auto verify
Gmail > Settings > Forwarding and POP/IMAP > Enable IMAP. Turn on 2-step verification, then
create an App Password (myaccount.google.com/apppasswords) and use it as GMAIL_APP_PASSWORD.

## Important: data on Render Free
Render Free wipes local files on every restart or redeploy, so users, premium and orders
stored in bot.db are lost. For real use attach a persistent disk (paid) and set DB_PATH to it,
e.g. /data/bot.db, or move to a host with a disk.
