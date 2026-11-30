[README-Render.txt](https://github.com/user-attachments/files/35625062/README-Render.txt)
# RewardsHubUKBot — Render webhook deployment

This version uses Telegram webhooks and is intended for the existing Render **Free Web Service**.
It does not use polling and does not require a paid Background Worker.

## Render settings

Build command:
`pip install -r requirements.txt`

Start command:
`python bot.py`

Environment variables:
- `BOT_TOKEN`: your current BotFather token (keep private).
- `ADMIN_IDS`: your Telegram numeric admin ID(s), comma-separated.
- `PYTHON_VERSION`: `3.12.11`
- `DB_FILE`: optional; defaults to `rewards.db`.

Render automatically provides `RENDER_EXTERNAL_URL`. If it does not appear, add:
- `WEBHOOK_URL`: your service's public `https://...onrender.com` URL.

## Important

- Revoke the bot token that was exposed in deployment logs, then set the replacement in Render.
- Do not commit tokens or secrets to GitHub.
- This is a rewards tracker: only credit genuine, verified rewards. Do not charge an upfront fee to release withdrawals.
- `/approve` marks a request approved; it does not transfer money. Payout must be handled separately and accurately.
- A free Render service's local filesystem may be ephemeral. SQLite data can be lost on redeploy/restart unless you use persistent storage or an external database.
