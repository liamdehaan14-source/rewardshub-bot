import logging
import os
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", "./rewards.sqlite3")
CURRENCY = os.getenv("CURRENCY", "GBP")
WELCOME_PROMO = int(os.getenv("WELCOME_PROMO_PENCE", "5000"))
MIN_WITHDRAWAL = int(os.getenv("MIN_WITHDRAWAL_PENCE", "1000000"))
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()}

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


def money(pence: int) -> str:
    return f"£{pence / 100:,.2f}"


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS members (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            promo_pence INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount_pence INTEGER NOT NULL,
            bucket TEXT NOT NULL CHECK(bucket IN ('earned','promo')),
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS withdrawals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            amount_pence INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            admin_note TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """)


def earned_balance(user_id: int) -> int:
    with db() as con:
        row = con.execute(
            "SELECT COALESCE(SUM(amount_pence),0) AS total FROM ledger WHERE user_id=? AND bucket='earned'",
            (user_id,),
        ).fetchone()
        paid = con.execute(
            "SELECT COALESCE(SUM(amount_pence),0) AS total FROM withdrawals WHERE user_id=? AND status='paid'",
            (user_id,),
        ).fetchone()
        pending = con.execute(
            "SELECT COALESCE(SUM(amount_pence),0) AS total FROM withdrawals WHERE user_id=? AND status='pending'",
            (user_id,),
        ).fetchone()
    return int(row["total"]) - int(paid["total"]) - int(pending["total"])


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id in ADMIN_IDS)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        existing = con.execute("SELECT user_id FROM members WHERE user_id=?", (u.id,)).fetchone()
        if not existing:
            con.execute(
                "INSERT INTO members(user_id,username,first_name,promo_pence,created_at) VALUES(?,?,?,?,?)",
                (u.id, u.username or "", u.first_name or "", WELCOME_PROMO, now),
            )
            con.execute(
                "INSERT INTO ledger(user_id,amount_pence,bucket,reason,created_at) VALUES(?,?,?,?,?)",
                (u.id, WELCOME_PROMO, "promo", "Welcome promotional credit (non-withdrawable)", now),
            )
    await update.message.reply_text(
        "Welcome to the Rewards Platform.\\n\\n"
        f"Your welcome promotional credit is {money(WELCOME_PROMO)}. "
        "It is promotional, non-withdrawable and separate from earned rewards.\\n\\n"
        "Complete eligible activities to earn withdrawable rewards. No payment is required to unlock withdrawals.\\n"
        "Use /balance to view your account or /help for commands."
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    with db() as con:
        promo = con.execute(
            "SELECT COALESCE(SUM(amount_pence),0) AS total FROM ledger WHERE user_id=? AND bucket='promo'",
            (uid,),
        ).fetchone()["total"]
        pending = con.execute(
            "SELECT COALESCE(SUM(amount_pence),0) AS total FROM withdrawals WHERE user_id=? AND status='pending'",
            (uid,),
        ).fetchone()["total"]
    earned = earned_balance(uid)
    await update.message.reply_text(
        f"Account balance\\n"
        f"Withdrawable earned rewards: {money(earned)}\\n"
        f"Pending withdrawal requests: {money(int(pending))}\\n"
        f"Promotional credit (not withdrawable): {money(int(promo))}\\n"
        f"Minimum withdrawal: {money(MIN_WITHDRAWAL)}"
    )


async def withdraw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    available = earned_balance(uid)
    if available < MIN_WITHDRAWAL:
        await update.message.reply_text(
            f"You need at least {money(MIN_WITHDRAWAL)} in verified, withdrawable rewards. "
            f"Your currently available earned balance is {money(available)}. "
            "Promotional credit does not count toward the threshold. No upfront payment is required."
        )
        return
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        cur = con.execute(
            "INSERT INTO withdrawals(user_id,amount_pence,status,created_at,updated_at) VALUES(?,?,?,?,?)",
            (uid, available, "pending", now, now),
        )
        request_id = cur.lastrowid
    await update.message.reply_text(
        f"Withdrawal request #{request_id} submitted for {money(available)}. "
        "It is pending manual review. No release fee or advance payment is required."
    )
    for admin_id in ADMIN_IDS:
        try:
            await context.bot.send_message(
                admin_id,
                f"New withdrawal request #{request_id}\\nUser: {uid}\\nAmount: {money(available)}"
            )
        except Exception:
            log.exception("Could not notify admin %s", admin_id)


async def credit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if len(context.args) < 3:
        await update.message.reply_text("Usage: /credit <telegram_user_id> <amount_gbp> <reason>")
        return
    try:
        uid = int(context.args[0])
        amount = int((Decimal(context.args[1]) * 100).quantize(Decimal("1")))
    except (ValueError, InvalidOperation):
        await update.message.reply_text("Invalid user ID or amount.")
        return
    reason = " ".join(context.args[2:]).strip()
    if amount <= 0 or not reason:
        await update.message.reply_text("Amount must be positive and a reason is required.")
        return
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        member = con.execute("SELECT user_id FROM members WHERE user_id=?", (uid,)).fetchone()
        if not member:
            await update.message.reply_text("That user has not registered with /start.")
            return
        con.execute(
            "INSERT INTO ledger(user_id,amount_pence,bucket,reason,created_at) VALUES(?,?,?,?,?)",
            (uid, amount, "earned", reason, now),
        )
    await update.message.reply_text(f"Credited {money(amount)} to user {uid} as verified earned rewards.")


async def withdrawals(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    with db() as con:
        rows = con.execute(
            "SELECT id,user_id,amount_pence,created_at FROM withdrawals WHERE status='pending' ORDER BY id"
        ).fetchall()
    if not rows:
        await update.message.reply_text("No pending withdrawal requests.")
        return
    lines = [f"#{r['id']} | user {r['user_id']} | {money(r['amount_pence'])} | {r['created_at']}" for r in rows]
    await update.message.reply_text("\\n".join(lines))


async def paid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /paid <request_id> <payment_reference>")
        return
    try:
        req_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid request ID.")
        return
    ref = " ".join(context.args[1:])
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        cur = con.execute(
            "UPDATE withdrawals SET status='paid',admin_note=?,updated_at=? WHERE id=? AND status='pending'",
            (f"Paid reference: {ref}", now, req_id),
        )
        if cur.rowcount == 0:
            await update.message.reply_text("Pending request not found.")
            return
        row = con.execute("SELECT user_id,amount_pence FROM withdrawals WHERE id=?", (req_id,)).fetchone()
    await update.message.reply_text(f"Request #{req_id} marked paid.")
    try:
        await context.bot.send_message(row["user_id"], f"Your withdrawal #{req_id} for {money(row['amount_pence'])} has been marked as paid.")
    except Exception:
        log.exception("Could not notify member")


async def reject(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if len(context.args) < 2:
        await update.message.reply_text("Usage: /reject <request_id> <reason>")
        return
    try:
        req_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid request ID.")
        return
    reason = " ".join(context.args[1:])
    now = datetime.now(timezone.utc).isoformat()
    with db() as con:
        cur = con.execute(
            "UPDATE withdrawals SET status='rejected',admin_note=?,updated_at=? WHERE id=? AND status='pending'",
            (reason, now, req_id),
        )
        if cur.rowcount == 0:
            await update.message.reply_text("Pending request not found.")
            return
        row = con.execute("SELECT user_id FROM withdrawals WHERE id=?", (req_id,)).fetchone()
    await update.message.reply_text(f"Request #{req_id} rejected.")
    try:
        await context.bot.send_message(row["user_id"], f"Your withdrawal #{req_id} was not approved. Reason: {reason}")
    except Exception:
        log.exception("Could not notify member")


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "/start - register\\n"
        "/balance - view balances\\n"
        "/withdraw - request withdrawal when eligible\\n"
        "/help - show help\\n\\n"
        "Promotional credit is non-withdrawable. Earned rewards must relate to genuine, verified activities. "
        "No payment is required to unlock a withdrawal."
    )


def main():
    if not TOKEN or TOKEN == "PASTE_YOUR_TELEGRAM_BOT_TOKEN_HERE":
        raise SystemExit("Set BOT_TOKEN in .env before starting.")
    if not ADMIN_IDS:
        raise SystemExit("Set at least one numeric Telegram ID in ADMIN_IDS in .env.")
    init_db()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("balance", balance))
    app.add_handler(CommandHandler("withdraw", withdraw))
    app.add_handler(CommandHandler("credit", credit))
    app.add_handler(CommandHandler("withdrawals", withdrawals))
    app.add_handler(CommandHandler("paid", paid))
    app.add_handler(CommandHandler("reject", reject))
    app.add_handler(CommandHandler("help", help_cmd))
    log.info("Rewards bot starting")
    app.run_polling()


if __name__ == "__main__":
    main()
