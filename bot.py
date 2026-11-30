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
import surveys

# ---------------- CONFIGURATION ----------------

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_IDS = {
    int(item.strip())
    for item in os.getenv("ADMIN_IDS", "").split(",")
    if item.strip().isdigit()
}

DB_FILE = os.getenv("DB_FILE", "rewards.db")
PORT = int(os.getenv("PORT", "10000"))
PUBLIC_URL = os.getenv("WEBHOOK_URL", os.getenv("RENDER_EXTERNAL_URL", "")).strip().rstrip("/")
WEBHOOK_PATH = os.getenv("WEBHOOK_PATH", secrets.token_urlsafe(24))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", secrets.token_urlsafe(32))

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("RewardsHubUKBot")


def connect_db():
    db = sqlite3.connect(DB_FILE, timeout=30)
    db.execute("PRAGMA busy_timeout = 30000")
    return db


def setup_database():
    with connect_db() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, username TEXT, name TEXT,
            balance TEXT NOT NULL DEFAULT '0.00')""")
        db.execute("""CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            amount TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(withdrawals)").fetchall()}
        if "fee" not in columns:
            db.execute("ALTER TABLE withdrawals ADD COLUMN fee TEXT NOT NULL DEFAULT '0.00'")
    surveys.setup_surveys()


def register_user(user):
    with connect_db() as db:
        db.execute("""INSERT INTO users(user_id,username,name) VALUES(?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,name=excluded.name""",
            (user.id, user.username, user.first_name))


def get_balance(user_id):
    with connect_db() as db:
        row = db.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
    return Decimal(row[0]) if row else Decimal("0.00")


def money(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💰 My Balance", callback_data="balance")],
        [InlineKeyboardButton("📋 Daily Surveys", callback_data="surveys")],
        [InlineKeyboardButton("🎁 Rewards", callback_data="rewards")],
        [InlineKeyboardButton("💳 Request Withdrawal", callback_data="withdraw")],
        [InlineKeyboardButton("📋 My Account", callback_data="account")],
        [InlineKeyboardButton("ℹ️ Help", callback_data="help")],
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    await update.effective_message.reply_text(
        f"Welcome to RewardsHubUK, {user.first_name}!\n\nYour rewards account is ready.\n\nChoose an option below to get started.",
        reply_markup=main_keyboard())


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = query.from_user
    register_user(user)
    if query.data == "withdraw_cancel":
        context.user_data.pop("pending_withdrawal_amount", None)
        await query.message.reply_text("Withdrawal cancelled. Your balance has not been changed.")
        return
    if query.data == "withdraw_confirm":
        raw_amount = context.user_data.pop("pending_withdrawal_amount", None)
        if not raw_amount:
            await query.message.reply_text("This withdrawal confirmation has expired. Please start again with /withdraw AMOUNT.")
            return
        amount = Decimal(raw_amount)
        fee = Decimal("5.00")
        payout = amount - fee
        with connect_db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT balance FROM users WHERE user_id=?", (user.id,)).fetchone()
            if not row or amount > Decimal(row[0]):
                await query.message.reply_text("Your available balance has changed. Please check your balance and try again.")
                return
            db.execute("UPDATE users SET balance=? WHERE user_id=?", (str(Decimal(row[0])-amount), user.id))
            cur = db.execute("INSERT INTO withdrawals(user_id,amount,fee) VALUES(?,?,?)", (user.id, str(amount), str(fee)))
            request_id = cur.lastrowid
        await query.message.reply_text(
            f"Withdrawal request #{request_id} submitted for review.\\n"
            f"Gross amount: £{amount:.2f}\\nService fee deducted: £{fee:.2f}\\n"
            f"Expected payout: £{payout:.2f}")
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    admin_id,
                    f"New withdrawal request #{request_id}\\nUser: {user.id}\\n"
                    f"Gross amount: £{amount:.2f}\\nService fee: £{fee:.2f}\\n"
                    f"Net payout: £{payout:.2f}\\nReview with /pending")
            except Exception:
                logger.exception("Admin notification failed")
        return
    if query.data == "surveys":
        await surveys.show_surveys(update, context)
        return
    if query.data == "home":
        await query.message.reply_text("Main menu:", reply_markup=main_keyboard())
        return
    if query.data == "balance":
        message = f"💰 Your available rewards balance: £{get_balance(user.id):.2f}\n\nOnly verified rewards are included."
    elif query.data == "rewards":
        message = "🎁 REWARDS\n\nRewards are credited only when verified and approved by an administrator."
    elif query.data == "withdraw":
        message = f"💳 WITHDRAWALS\n\nAvailable balance: £{get_balance(user.id):.2f}\n\nUse /withdraw AMOUNT to request a withdrawal.\n\nThere are no upfront withdrawal release fees."
    elif query.data == "account":
        message = f"📋 ACCOUNT\n\nName: {user.first_name}\nTelegram ID: {user.id}\nBalance: £{get_balance(user.id):.2f}"
    else:
        message = "ℹ️ HELP\n\nUse Daily Surveys to complete surveys. Use /withdraw AMOUNT to request a withdrawal."
    await query.message.reply_text(message, reply_markup=main_keyboard())


async def withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    register_user(user)
    if len(context.args) != 1:
        await update.effective_message.reply_text("Usage: /withdraw AMOUNT")
        return
    try:
        amount = money(context.args[0])
    except (InvalidOperation, ValueError):
        await update.effective_message.reply_text("Please enter a valid amount.")
        return
    fee = Decimal("5.00")
    if not amount.is_finite() or amount <= fee:
        await update.effective_message.reply_text("The withdrawal amount must be more than £5.00 so there is a positive payout after the service fee.")
        return
    balance = get_balance(user.id)
    if amount > balance:
        await update.effective_message.reply_text("You do not have enough available rewards.")
        return
    payout = amount - fee
    context.user_data["pending_withdrawal_amount"] = str(amount)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm withdrawal", callback_data="withdraw_confirm")],
        [InlineKeyboardButton("❌ Cancel", callback_data="withdraw_cancel")]
    ])
    await update.effective_message.reply_text(
        f"Please review your withdrawal before confirming.\\n\\n"
        f"Amount to be deducted from your balance: £{amount:.2f}\\n"
        f"Service fee: £{fee:.2f}\\n"
        f"You will receive: £{payout:.2f}\\n\\n"
        "The £5.00 fee is deducted from this withdrawal. No upfront payment is required.",
        reply_markup=keyboard)


def is_admin(user_id): return user_id in ADMIN_IDS


async def credit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    if len(context.args) != 2:
        await update.effective_message.reply_text("Usage: /credit USER_ID AMOUNT"); return
    try: user_id=int(context.args[0]); amount=money(context.args[1])
    except (ValueError,InvalidOperation):
        await update.effective_message.reply_text("Invalid user ID or amount."); return
    if user_id<=0 or not amount.is_finite() or amount<=0:
        await update.effective_message.reply_text("Enter a valid user ID and positive amount."); return
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT balance FROM users WHERE user_id=?",(user_id,)).fetchone()
        if not row:
            await update.effective_message.reply_text("User not found. They must send /start first."); return
        new_balance=Decimal(row[0])+amount
        db.execute("UPDATE users SET balance=? WHERE user_id=?",(str(new_balance),user_id))
    await update.effective_message.reply_text(f"£{amount:.2f} credited to user {user_id}.")
    try: await context.bot.send_message(user_id,f"🎁 You have received £{amount:.2f} in verified rewards.")
    except Exception: logger.warning("Could not notify credited user %s",user_id)


async def pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    with connect_db() as db:
        rows=db.execute("SELECT id,user_id,amount,created_at FROM withdrawals WHERE status='pending' ORDER BY id").fetchall()
    if not rows:
        await update.effective_message.reply_text("No pending withdrawals."); return
    for rid,uid,amount,created in rows:
        await update.effective_message.reply_text(f"Withdrawal #{rid}\nUser: {uid}\nAmount: £{amount}\nDate: {created}\n/approve {rid}\n/reject {rid}")


async def approve(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    if len(context.args)!=1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /approve REQUEST_ID"); return
    rid=int(context.args[0])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT user_id,amount,fee FROM withdrawals WHERE id=? AND status='pending'",(rid,)).fetchone()
        if not row:
            await update.effective_message.reply_text("Pending request not found."); return
        uid, gross, fee = row
        net = Decimal(gross) - Decimal(fee)
        db.execute("UPDATE withdrawals SET status='approved' WHERE id=?",(rid,))
    await update.effective_message.reply_text(f"Withdrawal #{rid} approved. Net payout to arrange: £{net:.2f} (gross £{Decimal(gross):.2f} less £{Decimal(fee):.2f} service fee).")
    try: await context.bot.send_message(uid,f"Your withdrawal request #{rid} has been approved for processing.\\nGross amount: £{Decimal(gross):.2f}\\nService fee deducted: £{Decimal(fee):.2f}\\nNet payout: £{net:.2f}")
    except Exception: pass


async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    if len(context.args)!=1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /reject REQUEST_ID"); return
    rid=int(context.args[0])
    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT user_id,amount FROM withdrawals WHERE id=? AND status='pending'",(rid,)).fetchone()
        if not row:
            await update.effective_message.reply_text("Pending request not found."); return
        uid,amount=row
        bal=db.execute("SELECT balance FROM users WHERE user_id=?",(uid,)).fetchone()
        if not bal:
            await update.effective_message.reply_text("User account not found."); return
        db.execute("UPDATE users SET balance=? WHERE user_id=?",(str(Decimal(bal[0])+Decimal(amount)),uid))
        db.execute("UPDATE withdrawals SET status='rejected' WHERE id=?",(rid,))
    await update.effective_message.reply_text(f"Withdrawal #{rid} rejected; reserved balance restored.")
    try: await context.bot.send_message(uid,"Your withdrawal was rejected; the reserved balance has been restored.")
    except Exception: pass


def main():
    if not TOKEN: raise RuntimeError("BOT_TOKEN is missing from environment variables.")
    if not ADMIN_IDS: raise RuntimeError("ADMIN_IDS is missing from environment variables.")
    if not PUBLIC_URL.startswith("https://"):
        raise RuntimeError("Render public URL not found. Set WEBHOOK_URL to your https:// service URL.")
    setup_database()
    app=Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("withdraw",withdraw))
    app.add_handler(CommandHandler("credit",credit))
    app.add_handler(CommandHandler("pending",pending))
    app.add_handler(CommandHandler("approve",approve))
    app.add_handler(CommandHandler("reject",reject))
    app.add_handler(CommandHandler("surveypending",surveys.surveypending))
    app.add_handler(CommandHandler("approvesurvey",surveys.approvesurvey))
    app.add_handler(CommandHandler("rejectsurvey",surveys.rejectsurvey))
    app.add_handler(CallbackQueryHandler(surveys.survey_callback, pattern=r"^survey:"))
    app.add_handler(CallbackQueryHandler(button_handler))
    logger.info("Starting RewardsHubUKBot webhook service.")
    app.run_webhook(listen="0.0.0.0", port=PORT, url_path=WEBHOOK_PATH,
                    webhook_url=f"{PUBLIC_URL}/{WEBHOOK_PATH}",
                    secret_token=WEBHOOK_SECRET, drop_pending_updates=False)


if __name__ == "__main__":
    main()
