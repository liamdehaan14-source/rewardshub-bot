"""Daily-life survey tasks for RewardsHubUK. No external AI API required."""
import os
import json
import random
import sqlite3
from datetime import date
from decimal import Decimal
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

DB_FILE = os.getenv("DB_FILE", "rewards.db")
ADMIN_IDS = {int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
REWARD_PENCE = 200

# Questions concern ordinary consumer preferences only. Never request sensitive data.
QUESTION_BANK = [
    ("How often do you do a supermarket shop?", ["Several times a week", "About once a week", "Every 2 weeks", "Less often"]),
    ("Which type of meal do you buy most often?", ["Ready meals", "Fresh ingredients", "Takeaway", "Meal kits"]),
    ("How do you usually discover new products?", ["In-store", "Social media", "Friends or family", "Online adverts"]),
    ("What matters most when choosing a household product?", ["Price", "Quality", "Brand", "Environmental impact"]),
    ("How often do you order food for delivery?", ["Several times a week", "About once a week", "A few times a month", "Rarely or never"]),
    ("Which streaming option do you use most?", ["Subscription streaming", "Free ad-supported services", "Live television", "I rarely watch TV"]),
    ("How do you usually travel for local journeys?", ["Walk or cycle", "Car", "Bus or train", "Other"]),
    ("When buying clothes, what matters most?", ["Price", "Comfort", "Style", "Durability"]),
    ("Where do you usually buy everyday essentials?", ["Supermarket", "High street shops", "Online", "Discount shops"]),
    ("How do you prefer to receive offers from brands?", ["Email", "App notifications", "Website", "I prefer no offers"]),
    ("Which device do you use most for browsing?", ["Mobile phone", "Laptop", "Tablet", "Desktop computer"]),
    ("What kind of leisure activity do you enjoy most?", ["Going out", "Gaming", "Watching films or TV", "Reading or hobbies"]),
    ("How often do you compare prices before buying?", ["Always", "Usually", "Sometimes", "Rarely"]),
    ("Which drinks do you buy most often?", ["Water", "Tea or coffee", "Soft drinks", "Juice"]),
    ("What would make an online shop easier to use?", ["Faster checkout", "Clearer product details", "More payment options", "Better delivery tracking"]),
    ("What would make a local survey more useful?", ["Shorter questions", "More relevant topics", "Clearer instructions", "More answer choices"]),
]

def db():
    con = sqlite3.connect(DB_FILE, timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    return con

def setup_surveys():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS survey_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, task_date TEXT NOT NULL,
            title TEXT NOT NULL, questions_json TEXT NOT NULL, UNIQUE(task_date,title))""")
        con.execute("""CREATE TABLE IF NOT EXISTS survey_progress (
            user_id INTEGER NOT NULL, task_id INTEGER NOT NULL, answers_json TEXT NOT NULL DEFAULT '{}',
            current_q INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'in_progress',
            PRIMARY KEY(user_id,task_id))""")
        con.execute("""CREATE TABLE IF NOT EXISTS survey_submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, task_id INTEGER NOT NULL,
            answers_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,task_id))""")

def todays_tasks():
    today = date.today().isoformat()
    with db() as con:
        count = con.execute("SELECT COUNT(*) FROM survey_tasks WHERE task_date=?", (today,)).fetchone()[0]
        if count < 4:
            rng = random.Random(today + "-RewardsHub")
            picks = rng.sample(QUESTION_BANK, 16)
            topics = [
                ("Everyday shopping habits", picks[0:4]),
                ("Food and leisure preferences", picks[4:8]),
                ("Everyday products and services", picks[8:12]),
                ("Technology and everyday choices", picks[12:16]),
            ]
            for title, questions in topics:
                con.execute("INSERT OR IGNORE INTO survey_tasks(task_date,title,questions_json) VALUES(?,?,?)",
                            (today, title, json.dumps(questions)))
        return con.execute("SELECT id,title FROM survey_tasks WHERE task_date=? ORDER BY id", (today,)).fetchall()

async def show_surveys(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    tasks = todays_tasks()
    lines = ["📋 DAILY LIFE SURVEYS", "", "Each approved completed survey earns £2.00.", ""]
    rows = []
    with db() as con:
        for task_id, title in tasks:
            done = con.execute("SELECT status FROM survey_submissions WHERE user_id=? AND task_id=?", (user_id, task_id)).fetchone()
            progress = con.execute("SELECT status FROM survey_progress WHERE user_id=? AND task_id=?", (user_id, task_id)).fetchone()
            status = "Submitted for review" if done else ("In progress" if progress else "Not started")
            lines.append(f"• {title} — £2.00 ({status})")
            if not done:
                rows.append([InlineKeyboardButton(f"Start: {title}", callback_data=f"survey:start:{task_id}")])
    if not rows:
        lines.append("\nYou've completed today's available surveys. Check back tomorrow.")
    rows.append([InlineKeyboardButton("⬅️ Main menu", callback_data="home")])
    markup = InlineKeyboardMarkup(rows)
    if update.callback_query:
        await update.callback_query.message.reply_text("\n".join(lines), reply_markup=markup)
    else:
        await update.effective_message.reply_text("\n".join(lines), reply_markup=markup)

async def survey_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    action = parts[1]
    user_id = q.from_user.id
    if action == "start":
        task_id = int(parts[2])
        with db() as con:
            task = con.execute("SELECT title,questions_json FROM survey_tasks WHERE id=?", (task_id,)).fetchone()
            submitted = con.execute("SELECT 1 FROM survey_submissions WHERE user_id=? AND task_id=?", (user_id,task_id)).fetchone()
            if not task or submitted:
                await q.message.reply_text("This survey is no longer available to you.")
                return
            con.execute("INSERT OR IGNORE INTO survey_progress(user_id,task_id) VALUES(?,?)", (user_id,task_id))
            progress = con.execute("SELECT answers_json,current_q FROM survey_progress WHERE user_id=? AND task_id=?", (user_id,task_id)).fetchone()
        await send_question(q.message, task_id, task[0], json.loads(task[1]), json.loads(progress[0]), progress[1])
    elif action == "answer":
        task_id, qi, oi = map(int, parts[2:5])
        with db() as con:
            task = con.execute("SELECT title,questions_json FROM survey_tasks WHERE id=?", (task_id,)).fetchone()
            progress = con.execute("SELECT answers_json,current_q,status FROM survey_progress WHERE user_id=? AND task_id=?", (user_id,task_id)).fetchone()
            if not task or not progress or progress[2] != "in_progress":
                await q.message.reply_text("Survey session not found. Open Daily Surveys to start again.")
                return
            questions = json.loads(task[1])
            if qi != progress[1] or qi >= len(questions) or oi >= len(questions[qi][1]):
                await q.message.reply_text("That answer is no longer current. Please reopen the survey.")
                return
            answers = json.loads(progress[0])
            answers[str(qi)] = questions[qi][1][oi]
            next_q = qi + 1
            if next_q == len(questions):
                con.execute("INSERT OR IGNORE INTO survey_submissions(user_id,task_id,answers_json) VALUES(?,?,?)",
                            (user_id,task_id,json.dumps(answers)))
                con.execute("UPDATE survey_progress SET answers_json=?,current_q=?,status='submitted' WHERE user_id=? AND task_id=?",
                            (json.dumps(answers),next_q,user_id,task_id))
                submission = con.execute("SELECT id FROM survey_submissions WHERE user_id=? AND task_id=?", (user_id,task_id)).fetchone()[0]
            else:
                con.execute("UPDATE survey_progress SET answers_json=?,current_q=? WHERE user_id=? AND task_id=?",
                            (json.dumps(answers),next_q,user_id,task_id))
                submission = None
        if submission:
            await q.message.reply_text(f"✅ Survey submitted for review!\nSubmission #{submission}\nReward: £2.00 after approval.")
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_message(admin_id, f"New survey submission #{submission}\nUser: {user_id}\nSurvey: {task[0]}\nReview with /surveypending")
                except Exception:
                    pass
        else:
            await send_question(q.message, task_id, task[0], questions, answers, next_q)

async def send_question(message, task_id, title, questions, answers, qi):
    if qi >= len(questions):
        await message.reply_text("Survey complete.")
        return
    prompt, options = questions[qi]
    buttons = [[InlineKeyboardButton(option, callback_data=f"survey:answer:{task_id}:{qi}:{i}")]
               for i, option in enumerate(options)]
    await message.reply_text(f"📝 {title}\nQuestion {qi+1} of {len(questions)}\n\n{prompt}",
                             reply_markup=InlineKeyboardMarkup(buttons))

def admin(user_id):
    return user_id in ADMIN_IDS

async def surveypending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied.")
        return
    with db() as con:
        rows = con.execute("""SELECT s.id,s.user_id,t.title,s.created_at FROM survey_submissions s
            JOIN survey_tasks t ON t.id=s.task_id WHERE s.status='pending' ORDER BY s.id""").fetchall()
    if not rows:
        await update.effective_message.reply_text("No pending survey submissions.")
        return
    for sid, uid, title, created in rows:
        await update.effective_message.reply_text(f"Submission #{sid}\nUser: {uid}\nSurvey: {title}\nDate: {created}\n/approvesurvey {sid}\n/rejectsurvey {sid}")

async def approvesurvey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    if len(context.args)!=1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /approvesurvey SUBMISSION_ID"); return
    sid=int(context.args[0])
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row=con.execute("SELECT user_id FROM survey_submissions WHERE id=? AND status='pending'",(sid,)).fetchone()
        if not row:
            await update.effective_message.reply_text("Pending submission not found."); return
        uid=row[0]
        user=con.execute("SELECT balance FROM users WHERE user_id=?",(uid,)).fetchone()
        if not user:
            await update.effective_message.reply_text("User account not found."); return
        new_balance=Decimal(user[0])+Decimal("2.00")
        con.execute("UPDATE users SET balance=? WHERE user_id=?",(str(new_balance),uid))
        con.execute("UPDATE survey_submissions SET status='approved' WHERE id=?",(sid,))
    await update.effective_message.reply_text(f"Submission #{sid} approved; £2.00 credited to user {uid}.")
    try: await context.bot.send_message(uid,"🎉 Your survey was approved. £2.00 has been added to your RewardsHub balance.")
    except Exception: pass

async def rejectsurvey(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not admin(update.effective_user.id):
        await update.effective_message.reply_text("Access denied."); return
    if len(context.args)!=1 or not context.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /rejectsurvey SUBMISSION_ID"); return
    sid=int(context.args[0])
    with db() as con:
        cur=con.execute("UPDATE survey_submissions SET status='rejected' WHERE id=? AND status='pending'",(sid,))
        if cur.rowcount==0:
            await update.effective_message.reply_text("Pending submission not found."); return
        row=con.execute("SELECT user_id FROM survey_submissions WHERE id=?",(sid,)).fetchone()
        if row:
            con.execute("UPDATE survey_progress SET status='rejected' WHERE user_id=? AND task_id=(SELECT task_id FROM survey_submissions WHERE id=?)",(row[0],sid))
    await update.effective_message.reply_text(f"Submission #{sid} rejected.")
    try: await context.bot.send_message(row[0],"Your survey submission was not approved. You can try another available survey.")
    except Exception: pass
