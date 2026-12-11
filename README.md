# Join Request DM Bot

Sends a DM to everyone who has a **pending join request** on your channel or group, counts every
request that is already waiting, accepts pending requests on demand, free weekly credits, UPI
premium, admin panel, refer & earn.

Everything that touches Telegram is done by **your own logged-in Telegram account**, not by the
bot. A Bot API bot cannot open a chat with a user who has never started it, and it cannot read
join requests unless it is an admin — so the bot is only the control panel, and your account does
the work.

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
   **skips that step** and the account is connected

The session string is stored in the `accounts` table. Join-request DMs, join-request counting and
request approval are all done from that account.

> A session string is full access to that Telegram account. Keep the database private.

## Adding a channel — send a link, no bot admin needed
There is **no "Add Channel" button and no channel-adding flow**. You give the bot the link:

1. Main Menu > **Join Request DM**
2. Send the link, e.g. `https://t.me/yourchannel`, a private invite link
   `https://t.me/+AbCdEf123`, `@yourchannel`, or a numeric id
3. The bot resolves the link **as your logged-in account** and checks that **your account** is an
   admin there. The bot itself does **not** need to be in the channel or be an admin.
4. It then reads **every join request already pending** on that channel (paginated, up to 5000)
   and shows the count.

If your account is not an admin, or has no invite permission, the bot says so and does not add
the channel.

## Seeing who is waiting — name and date
Before you send anything you can see exactly who is waiting:

- The channel panel has a **📋 View Pending List (N)** button.
- It lists each requester as **Name (@username)** with the **date they asked to join**, newest
  first, up to 20 entries, then "… and N more".
- The same list is shown automatically right after you add a channel, and again in the
  **Send DMs** screen above the 10 / 50 / 100 / All buttons.

Names come from Telegram: the importer record only carries a user id, so the bot resolves the
users in batches of 100. If a user cannot be resolved (deleted account, privacy), the row falls
back to `@username` or the numeric id, and the date is still shown.

## Sending the DMs
1. Open the channel panel and tap **Send DMs (N)** — this re-reads the pending requests from
   Telegram so the count is always current
2. The list of requesters (name + date) is shown above the buttons
3. Choose how many to message: 10, 50, 100, or **All (N)**
4. The bot sends your welcome message to each pending requester from your account

Each successful DM costs **1 credit**. Free users get **100 credits every week**; premium is
unlimited. A DM that fails costs nothing and the request stays pending, so you can retry it.

## Accept Pending
**Accept Pending** is a separate option in the main menu (and in the channel panel it is not
duplicated). It approves pending requests from your account, in batches of 10 / 50 / 100 / all.

## Gmail auto verify
Gmail > Settings > Forwarding and POP/IMAP > Enable IMAP. Turn on 2-step verification, then
create an App Password (myaccount.google.com/apppasswords) and use it as GMAIL_APP_PASSWORD.

## Important: data on Render Free
Render Free wipes local files on every restart or redeploy, so users, accounts, premium and orders
stored in bot.db are lost. For real use attach a persistent disk (paid) and set DB_PATH to it,
e.g. /data/bot.db, or move to a host with a disk.
