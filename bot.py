import os
import sqlite3
import logging
import secrets
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

# ---------------- CONFIGURATION ----------------

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(item.strip())
    for item in os.getenv("ADMIN_IDS", "").split(",")
    if item.strip().isdigit()
}

DB_FILE = os.getenv("DB_FILE", "rewards.db")
PORT = int(os.getenv("PORT", "10000"))

# Render supplies RENDER_EXTERNAL_URL for a deployed Web Service.
PUBLIC_URL = os.getenv("WEBHOOK_URL", os.getenv("RENDER_EXTERNAL_URL", "")).strip().rstrip("/")

# A fresh secret path and Telegram webhook secret are generated on each start
# unless explicitly supplied as environment variables.
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", secrets.token_urlsafe(24))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", secrets.token_urlsafe(32))

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
# Avoid logging full Telegram URLs, which can contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("RewardsHubUKBot")


# ---------------- DATABASE ----------------

def connect_db():
    db = sqlite3.connect(DB_FILE, timeout=30)
    db.execute("PRAGMA busy_timeout = 30000")
    return db


def setup_database():
    with connect_db() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                name TEXT,
                balance TEXT NOT NULL DEFAULT '0.00'
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                amount TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)


def register_user(user):
    with connect_db() as db:
        db.execute("""
            INSERT INTO users (user_id, username, name)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                name = excluded.name
        """, (user.id, user.username, user.first_name))


def get_balance(user_id):
    with connect_db() as db:
        result = db.execute(
            "SELECT balance FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return Decimal(result[0]) if result else Decimal("0.00")


def money(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ---------------- MAIN MENU ----------------

def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 My Balance", callback_data="balance")],
        [InlineKeyboardButton("🎁 Rewards", callback_data="rewards")],
        [InlineKeyboardButton("💳 Request Withdrawal", callback_data="withdraw")],
        [InlineKeyboardButton("📋 My Account", callback_data="account")],
        [InlineKeyboardButton("ℹ️ Help", callback_data="help")],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    await update.effective_message.reply_text(
        f"Welcome to RewardsHubUK, {user.first_name}!\n\n"
        "Your rewards account is ready.\n\n"
        "Choose an option below to get started.",
        reply_markup=main_keyboard(),
    )


# ---------------- MENU BUTTONS ----------------

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    user = query.from_user
    user_id = user.id
    register_user(user)

    if query.data == "balance":
        balance = get_balance(user_id)
        message = (
            f"💰 Your available rewards balance: £{balance:.2f}\n\n"
            "Only verified rewards are included."
        )
    elif query.data == "rewards":
        message = (
            "🎁 REWARDS\n\n"
            "Rewards are credited only when they have been "
            "verified and approved by an administrator."
        )
    elif query.data == "withdraw":
        balance = get_balance(user_id)
        message = (
            "💳 WITHDRAWALS\n\n"
            f"Available balance: £{balance:.2f}\n\n"
            "Use /withdraw AMOUNT to request a withdrawal.\n\n"
            "There are no upfront withdrawal release fees. "
            "Requests are subject to verification."
        )
    elif query.data == "account":
        message = (
            "📋 ACCOUNT\n\n"
            f"Name: {user.first_name}\n"
            f"Telegram ID: {user_id}\n"
            f"Balance: £{get_balance(user_id):.2f}"
        )
    else:
        message = (
            "ℹ️ HELP\n\n"
            "Use the menu to view your balance and rewards.\n"
            "Use /withdraw AMOUNT to request a withdrawal.\n"
            "Contact support for account assistance."
        )

    await query.message.reply_text(message, reply_markup=main_keyboard())


# ---------------- WITHDRAWALS ----------------

async def withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    user_id = user.id
    register_user(user)

    if len(context.args) != 1:
        await update.effective_message.reply_text("Usage: /withdraw 10.00")
        return

    try:
        amount = money(context.args[0])
    except (InvalidOperation, ValueError):
        await update.effective_message.reply_text("Please enter a valid amount.")
        return

    if not amount.is_finite() or amount <= 0:
        await update.effective_message.reply_text(
            "Withdrawal amount must be greater than zero."
        )
        return

    # Reserve funds and create the request in one database transaction.
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT balance FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        if not row:
            await update.effective_message.reply_text("Account not found. Send /start first.")
            return

        balance = Decimal(row[0])
        if amount > balance:
            await update.effective_message.reply_text(
                "You do not have enough available rewards."
            )
            return

        new_balance = balance - amount
        db.execute(
            "UPDATE users SET balance = ? WHERE user_id = ?",
            (str(new_balance), user_id),
        )
        cursor = db.execute(
            "INSERT INTO withdrawals (user_id, amount) VALUES (?, ?)",
            (user_id, str(amount)),
        )
        request_id = cursor.lastrowid

    await update.effective_message.reply_text(
        f"Your withdrawal request #{request_id} for £{amount:.2f} "
        "has been submitted for review.\n\n"
        "No upfront fee has been charged."
    )

    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                admin_id,
                f"New withdrawal request #{request_id}\n"
                f"User: {user_id}\n"
                f"Amount: £{amount:.2f}\n\n"
                "Review with /pending",
            )
        except Exception:
            logger.exception("Could not notify an admin.")


# ---------------- ADMIN COMMANDS ----------------

def is_admin(user_id):
    return user_id in ADMIN_IDS


async def credit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return

    if len(context.args) != 2:
        await update.effective_message.reply_text("Usage: /credit USER_ID AMOUNT")
        return

    try:
        user_id = int(context.args[0])
        amount = money(context.args[1])
    except (ValueError, InvalidOperation):
        await update.effective_message.reply_text("Invalid user ID or amount.")
        return

    if user_id <= 0 or not amount.is_finite() or amount <= 0:
        await update.effective_message.reply_text("Enter a valid user ID and positive amount.")
        return

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT balance FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        if not row:
            await update.effective_message.reply_text("User not found. They must send /start first.")
            return

        new_balance = Decimal(row[0]) + amount
        db.execute(
            "UPDATE users SET balance = ? WHERE user_id = ?",
            (str(new_balance), user_id),
        )

    await update.effective_message.reply_text(
        f"£{amount:.2f} credited to user {user_id}."
    )

    try:
        await context.bot.send_message(
            user_id,
            f"🎁 You have received £{amount:.2f} in verified rewards.",
        )
    except Exception:
        logger.warning("Could not notify credited user %s.", user_id)


async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return

    with connect_db() as db:
        rows = db.execute("""
            SELECT id, user_id, amount, created_at
            FROM withdrawals
            WHERE status = 'pending'
            ORDER BY id
        """).fetchall()

    if not rows:
        await update.effective_message.reply_text("No pending withdrawals.")
        return

    message = "PENDING WITHDRAWALS\n\n"
    for row in rows:
        message += (
            f"Request #{row[0]}\n"
            f"User: {row[1]}\n"
            f"Amount: £{row[2]}\n"
            f"Date: {row[3]}\n\n"
        )
    message += "Approve: /approve REQUEST_ID\nReject: /reject REQUEST_ID"
    await update.effective_message.reply_text(message)


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return

    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /approve REQUEST_ID")
        return

    request_id = int(context.args[0])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT user_id FROM withdrawals
            WHERE id = ? AND status = 'pending'
        """, (request_id,)).fetchone()

        if not row:
            await update.effective_message.reply_text("Pending request not found.")
            return

        db.execute(
            "UPDATE withdrawals SET status = 'approved' "
            "WHERE id = ? AND status = 'pending'",
            (request_id,),
        )
        user_id = row[0]

    await update.effective_message.reply_text(
        f"Request #{request_id} marked approved. "
        "Arrange and verify payment separately."
    )
    try:
        await context.bot.send_message(
            user_id,
            f"Your withdrawal request #{request_id} has been approved for processing.",
        )
    except Exception:
        logger.warning("Could not notify user %s about approval.", user_id)


async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return

    if len(context.args) != 1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /reject REQUEST_ID")
        return

    request_id = int(context.args[0])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT user_id, amount FROM withdrawals
            WHERE id = ? AND status = 'pending'
        """, (request_id,)).fetchone()

        if not row:
            await update.effective_message.reply_text("Pending request not found.")
            return

        user_id, amount_text = row
        balance_row = db.execute(
            "SELECT balance FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()

        if not balance_row:
            await update.effective_message.reply_text("User account not found; contact support.")
            return

        restored_balance = Decimal(balance_row[0]) + Decimal(amount_text)
        db.execute(
            "UPDATE users SET balance = ? WHERE user_id = ?",
            (str(restored_balance), user_id),
        )
        db.execute(
            "UPDATE withdrawals SET status = 'rejected' "
            "WHERE id = ? AND status = 'pending'",
            (request_id,),
        )

    await update.effective_message.reply_text(
        f"Request #{request_id} rejected. Reserved balance restored."
    )
    try:
        await context.bot.send_message(
            user_id,
            f"Your withdrawal request #{request_id} was rejected. "
            "The reserved balance has been restored.",
        )
    except Exception:
        logger.warning("Could not notify user %s about rejection.", user_id)


# ---------------- START WEBHOOK SERVER ----------------

def main():
    if not TOKEN:
        raise RuntimeError("BOT_TOKEN is missing from environment variables.")
    if not ADMIN_IDS:
        raise RuntimeError("ADMIN_IDS is missing from environment variables.")
    if not PUBLIC_URL.startswith("https://"):
        raise RuntimeError(
            "Render public URL not found. Set WEBHOOK_URL to your https:// service URL."
        )

    setup_database()

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("withdraw", withdraw))
    app.add_handler(CommandHandler("credit", credit))
    app.add_handler(CommandHandler("pending", pending))
    app.add_handler(CommandHandler("approve", approve))
    app.add_handler(CommandHandler("reject", reject))
    app.add_handler(CallbackQueryHandler(button_handler))

    webhook_url = f"{PUBLIC_URL}/{WEBHOOK_PATH}"
    logger.info("Starting RewardsHubUKBot webhook service.")

    # run_webhook starts the Telegram webhook endpoint and binds to Render's port.
    app.run_webhook(
        listen="0.0.0.0",
        port=PORT,
        url_path=WEBHOOK_PATH,
        webhook_url=webhook_url,
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=False,
    )


if __name__ == "__main__":
    main()
