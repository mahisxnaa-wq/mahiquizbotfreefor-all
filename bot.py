import logging
import asyncio
import io
import os
import re
import json
import time
import datetime
import threading
import urllib.parse
import httpx
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Dict, Any, Optional

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Poll,
    InlineQueryResultArticle,
    InlineQueryResultCachedPhoto,
    InputTextMessageContent,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    PollAnswerHandler,
    ConversationHandler,
    ChatMemberHandler,
    ContextTypes,
    filters,
    InlineQueryHandler,
)
from telegram.request import HTTPXRequest

import textwrap
from PIL import Image, ImageDraw, ImageFont

import config
from database import Database
from parser import parse_questions_from_text

try:
    from image_generator import create_question_image, create_quiz_banner_image
except ImportError:
    try:
        from image_generator import create_question_image
    except Exception:
        def create_question_image(*args, **kwargs):
            return None

    def create_quiz_banner_image(
        title: str,
        total_q: int,
        timer: int,
        creator_name: str = "MAHI 💖",
        quiz_id: str = "QUIZ"
    ) -> io.BytesIO:
        """Quiz Card ke liye ek super attractive HD Poster / Banner create karta hai"""
        width, height = 1200, 675
        bg_color = (20, 24, 45)
        card_bg = (30, 36, 68)
        accent_pink = (255, 105, 180)
        accent_blue = (78, 161, 255)
        gold_color = (255, 215, 0)
        text_white = (255, 255, 255)
        subtext_color = (190, 205, 235)

        img = Image.new("RGB", (width, height), bg_color)
        draw = ImageDraw.Draw(img)

        margin = 35
        draw.rounded_rectangle(
            [margin - 5, margin - 5, width - margin + 5, height - margin + 5],
            radius=28,
            outline=accent_pink,
            width=3
        )
        draw.rounded_rectangle(
            [margin, margin, width - margin, height - margin],
            radius=25,
            fill=card_bg
        )

        try:
            header_font = ImageFont.truetype("arial.ttf", 26)
            title_font = ImageFont.truetype("arial.ttf", 46)
            stat_num_font = ImageFont.truetype("arial.ttf", 36)
            stat_label_font = ImageFont.truetype("arial.ttf", 22)
            footer_font = ImageFont.truetype("arial.ttf", 24)
        except Exception:
            header_font = ImageFont.load_default()
            title_font = ImageFont.load_default()
            stat_num_font = ImageFont.load_default()
            stat_label_font = ImageFont.load_default()
            footer_font = ImageFont.load_default()

        draw.text((margin + 45, margin + 35), "🎀 MAHI QUIZ BOT · LIVE CONTEST ✨", fill=accent_pink, font=header_font)
        draw.line([(margin + 45, margin + 75), (width - margin - 45, margin + 75)], fill=(65, 80, 130), width=2)

        clean_title = (title or "Quiz Contest").strip()
        wrapped_title = textwrap.fill(clean_title, width=32)
        draw.text((margin + 45, margin + 110), wrapped_title, fill=text_white, font=title_font)

        stats_y = margin + 330
        card_width = 320
        card_height = 130
        spacing = 40
        start_x = margin + 55

        stat_data = [
            ("TOTAL SAWAL", f"{total_q} Questions", accent_blue),
            ("TIMER", f"{timer}s Har Sawal", gold_color),
            ("CREATOR", f"{creator_name[:18]}", accent_pink)
        ]

        for i, (label, val, accent) in enumerate(stat_data):
            x = start_x + i * (card_width + spacing)
            draw.rounded_rectangle(
                [x, stats_y, x + card_width, stats_y + card_height],
                radius=18,
                fill=(42, 50, 92),
                outline=accent,
                width=2
            )
            draw.text((x + 25, stats_y + 22), label, fill=subtext_color, font=stat_label_font)
            draw.text((x + 25, stats_y + 60), val, fill=text_white, font=stat_num_font)

        footer_y = height - margin - 65
        draw.line([(margin + 45, footer_y - 15), (width - margin - 45, footer_y - 15)], fill=(65, 80, 130), width=2)
        draw.text((margin + 50, footer_y), f"🆔 QUIZ ID: {quiz_id}", fill=gold_color, font=footer_font)
        draw.text((width - margin - 350, footer_y), "🎯 100% Free Sabke Liye · Play Now ▶️", fill=subtext_color, font=footer_font)

        bio = io.BytesIO()
        bio.name = f"quiz_{quiz_id}.jpg"
        img.save(bio, "JPEG", quality=92)
        bio.seek(0)
        return bio

# Logging setup
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

db = Database()

# States for /newquiz Conversation
TITLE, QUESTION_PROMPT, OPTIONS_PROMPT, CORRECT_PROMPT, EXPLANATION_PROMPT, TIMER, PHOTO_PROMPT = range(7)

# States for /edit Conversation
EDIT_MENU, EDIT_NAME_INPUT, EDIT_TIMER_INPUT, EDIT_ADD_Q_INPUT, EDIT_REMOVE_Q_INPUT, EDIT_PHOTO_INPUT = range(10, 16)

# In-memory tracking of active quiz sessions: chat_id -> SessionData
active_sessions: Dict[int, Dict[str, Any]] = {}

EXPLANATION_PREFIXES = ["ex:-", "ex:", "ex-", "ex.-", "ex ", "exp:-", "exp:", "exp-", "exp.-", "exp ", "example:", "example-", "example ", "explanation:", "explanation-", "explanation ", "vyakhya:", "व्याख्या:", "व्याख्या:-", "व्याख्या-", "note:", "hint:"]

def is_exp_line(line: str) -> bool:
    l = line.lower().strip()
    l_clean = re.sub(r'^(?:[a-z0-9][\.\)]|\([a-z0-9]\))\s*', '', l).strip()
    return any(l.startswith(p) or l_clean.startswith(p) for p in EXPLANATION_PREFIXES)

def extract_exp_text(line: str) -> str:
    cleaned = re.sub(r'^(?:[a-z0-9][\.\)]|\([a-z0-9]\))\s*', '', line.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r'^(?:ex(?:p(?:lanation)?)?|vyakhya|व्याख्या)\s*[:=\.\-]+\s*', '', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


# ---------------------- RENDER HEALTH-CHECK SERVER ----------------------

class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.send_header("Content-Length", "30")
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.send_header("Content-Length", "30")
        self.end_headers()
        self.wfile.write(b"Quiz Bot is alive and running!")

    def do_POST(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return

def run_health_server():
    try:
        port = int(os.environ.get("PORT", 8080))
        server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
        logger.info(f"Health check web server successfully started on port {port}")
        server.serve_forever()
    except Exception as e:
        logger.error(f"Error starting health check server: {e}")


# ---------------------- COMMAND HANDLERS ----------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    chat = update.effective_chat
    chat_id = chat.id
    await db.register_user(user.id, user.username, user.first_name)

    # Deep link check: /start play_QUIZID ya /start QUIZID
    if context.args and len(context.args) > 0:
        raw_arg = context.args[0].split("@")[0].strip()
        quiz_id = raw_arg[5:] if raw_arg.startswith("play_") else raw_arg
        if quiz_id:
            quiz = await db.get_quiz(quiz_id)
            if quiz:
                if chat.type != "private":
                    if not await is_group_admin(update, context):
                        return ConversationHandler.END
                    # Group me pehle timer select karne ka option dikhao
                    await send_group_timer_prompt(quiz_id, chat_id, context)
                    return ConversationHandler.END
                else:
                    # Private me sundar photo quiz card dikhao
                    await send_quiz_card(
                        chat_id,
                        quiz_id,
                        quiz["title"],
                        quiz.get("questions", []),
                        quiz.get("timer_seconds", 20),
                        quiz.get("creator_name", "MAHI 💖"),
                        context
                    )
                    return ConversationHandler.END

    # Agar group me /start bheja hai bina quiz ID ke
    if chat.type != "private":
        bot_username = (await context.bot.get_me()).username
        keyboard = [
            [InlineKeyboardButton(" Naya Quiz Banayein (Private Me) 🎀", url=f"https://t.me/{bot_username}?start=newquiz")]
        ]
        await update.message.reply_text(
            "Arey re! 🥺 Quiz creation group me nahi hota ji!\n\n"
            "Group me hum sirf **masti se quiz khelte hain!** 🎯\n"
            "Naya quiz banane ke liye mujhe **Private (DM) me message karo na**! 💖",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return ConversationHandler.END

    # Private chat me seedha quiz creation shuru karo
    context.user_data.clear()
    context.user_data["questions"] = []

    await update.message.reply_text(
        "📜 Send the quiz name.\n*(Cancel: /cancel)*",
        parse_mode=ParseMode.MARKDOWN
    )
    return TITLE


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📖 **Bot Help Guide:** 🎀\n\n"
        "• `/start` ya `/newquiz` - Naya quiz banayein \n"
        "• `/quizzes` - Saare quizzes ki list dekho 📋\n"
        "• `/leaderboard` - Sabse aage kaun hai dekho 🏆\n"
        "• `/edit QUIZ_ID` - Apne quiz me kuch bhi badlo ✏️\n"
        "• `/cancel` - Chalu kaam band karna ho toh bolo 🥺\n\n"
        "📝 **Ek Saath Saare Questions Kaise Bhejein:**\n"
        "Seedha text paste kar do ya `.txt` file bhej do na:\n"
        "```\n"
        "Sawal yahan likho?\n"
        "Option 1\n"
        "Option 2\n"
        "Option 3 ✅\n"
        "Option 4\n"
        "Ex:- Explanation yahan likhein\n"
        "```"
    )
    if update.callback_query:
        await update.callback_query.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN)
    else:
        await update.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN)


# ---------------------- STEP-BY-STEP QUIZ CREATOR ----------------------

async def newquiz_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type != "private":
        bot_username = (await context.bot.get_me()).username
        keyboard = [
            [InlineKeyboardButton(" Naya Quiz Banayein (Private Me) 🎀", url=f"https://t.me/{bot_username}?start=newquiz")]
        ]
        await update.message.reply_text(
            "Arey re! 🥺 Quiz creation group me nahi hota ji!\n\n"
            "Naya quiz banane ke liye mujhe **Private (DM) me message karo na**! 💖",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return ConversationHandler.END

    context.user_data.clear()
    context.user_data["questions"] = []

    await update.message.reply_text(
        "📜 Send the quiz name.\n*(Cancel: /cancel)*",
        parse_mode=ParseMode.MARKDOWN
    )
    return TITLE


async def newquiz_title(update: Update, context: ContextTypes.DEFAULT_TYPE):
    title = update.message.text.strip()
    context.user_data["title"] = title

    await update.message.reply_text(
        f"✅ **Title:** {title}\n\nAb **Questions** bhejein (text paste ya `.txt` file).\nComplete hone par **`/done`** likhein.",
        parse_mode=ParseMode.MARKDOWN
    )
    return QUESTION_PROMPT


async def newquiz_question(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if text.lower() == "/done":
        return await newquiz_finish(update, context)

    # Check agar user ne pura question + options ya multiple questions paste kar diye
    parsed = parse_questions_from_text(text)
    if parsed:
        context.user_data["questions"].extend(parsed)
        count = len(parsed)
        total = len(context.user_data["questions"])
        await update.message.reply_text(
            f"Waaaah! **{count} Questions** add ho gaye! 🎉 (Total: {total})\n\n"
            "Aur bhejna hai toh bhejte laho, ya phir **`/done`** bol do na! 🐥",
            parse_mode=ParseMode.MARKDOWN
        )
        return QUESTION_PROMPT

    context.user_data["current_question"] = text
    await update.message.reply_text(
        "Ab is sawal ke **Options** batao na (har option nayi line me):\n\n"
        "Jaise aese:\n"
        "Option 1\n"
        "Option 2\n"
        "Option 3\n"
        "Option 4 🌸"
    )
    return OPTIONS_PROMPT


async def newquiz_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Agar user /newquiz ke dauran seedha .txt file bhej de"""
    doc = update.message.document
    if doc.file_name and doc.file_name.lower().endswith((".txt", ".text")):
        file = await doc.get_file()
        byte_content = await file.download_as_bytearray()
        raw_text = byte_content.decode("utf-8", errors="ignore")
        parsed = parse_questions_from_text(raw_text)
        if parsed:
            context.user_data["questions"].extend(parsed)
            count = len(parsed)
            await update.message.reply_text(
                f"✅ **{count} Questions** add ho gaye.\nAur bhejein ya /done likhein.",
                parse_mode=ParseMode.MARKDOWN
            )
            return QUESTION_PROMPT
        else:
            await update.message.reply_text("Arey re! File me sawal samajh nahi aaye mujhe 🥺 Ek baar format check karo na.")
            return QUESTION_PROMPT
    else:
        await update.message.reply_text("Gandi baat! 🥺 Sirf `.txt` file bhejo ya text paste karo na.")
        return QUESTION_PROMPT


async def newquiz_options(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw_lines = [line.strip() for line in update.message.text.split("\n") if line.strip()]
    if len(raw_lines) < 2:
        await update.message.reply_text("Arey re! Kam se kam 2 options toh do na 🥺 Dobara bhejo:")
        return OPTIONS_PROMPT

    context.user_data["current_options"] = raw_lines[:10]

    opts_display = "\n".join([f"{i+1}) {opt}" for i, opt in enumerate(context.user_data["current_options"])])
    await update.message.reply_text(
        f"Options note kar liye maine! 🎀\n\n{opts_display}\n\n"
        "Inme se **Sahi wala Answer kaunsa number hai?** jaldi batao na (1, 2, 3, ya 4): 🥺👉👈"
    )
    return CORRECT_PROMPT


async def newquiz_correct(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    if not text.isdigit():
        await update.message.reply_text("Hawww! Sirf number likho na (jaise: 1, 2, 3) 🥺:")
        return CORRECT_PROMPT

    correct_idx = int(text) - 1
    total_opts = len(context.user_data["current_options"])
    if not (0 <= correct_idx < total_opts):
        await update.message.reply_text(f"Gandi baat! 1 se {total_opts} ke beech ka number chuno na 🥺:")
        return CORRECT_PROMPT

    context.user_data["current_correct"] = correct_idx

    await update.message.reply_text(
        "💡 Is sawal ka koi **Pyala sa Explanation** dena hai kya?\n"
        "Agar nahi dena toh /skip bol do na! "
    )
    return EXPLANATION_PROMPT


async def newquiz_explanation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    explanation = "" if text.lower() == "/skip" else text

    q_data = {
        "question": context.user_data["current_question"],
        "options": context.user_data["current_options"],
        "correct_option_index": context.user_data["current_correct"],
        "explanation": explanation,
    }
    context.user_data["questions"].append(q_data)

    q_count = len(context.user_data["questions"])
    await update.message.reply_text(
        f"Yayyy! **Question #{q_count}** add ho gaya! 💖\n\n"
        "Agla sawal bhejo na, ya phir **`/done`** bol do! 🐣",
        parse_mode=ParseMode.MARKDOWN
    )
    return QUESTION_PROMPT


async def newquiz_finish(update: Update, context: ContextTypes.DEFAULT_TYPE):
    questions = context.user_data.get("questions", [])
    if not questions:
        await update.message.reply_text("❌ Koi question add nahi kiya gaya. Quiz cancel ho gaya.")
        return ConversationHandler.END

    # Timer pucho last me
    await update.message.reply_text(
        f"✅ **{len(questions)} Questions** ready!\n\nHar question ka **Timer (seconds me)** bhejein (e.g. `15`):",
        parse_mode=ParseMode.MARKDOWN
    )
    return TIMER


async def newquiz_timer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Timer set karke photo/poster prompt maangna"""
    text = update.message.text.strip()
    timer = int(text) if text.isdigit() and 5 <= int(text) <= 300 else config.DEFAULT_QUESTION_TIMER
    context.user_data["timer"] = timer

    await update.message.reply_text(
        "🖼️ Quiz ke liye **Cover Image** bhejein ya /skip likhein:",
        parse_mode=ParseMode.MARKDOWN
    )
    return PHOTO_PROMPT


async def newquiz_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Photo receive karna ya skip karke quiz finalize karna"""
    image_file_id = None
    if update.message.photo:
        image_file_id = update.message.photo[-1].file_id
    elif update.message.text and "/skip" in update.message.text.lower():
        image_file_id = None

    questions = context.user_data.get("questions", [])
    title = context.user_data.get("title", "Untitled Quiz")
    timer = context.user_data.get("timer", config.DEFAULT_QUESTION_TIMER)
    user = update.effective_user
    creator_name = user.first_name or user.username or "User"

    quiz_id = await db.create_quiz(
        creator_id=user.id,
        title=title,
        questions=questions,
        timer=timer,
        creator_name=creator_name,
        image_file_id=image_file_id
    )

    await send_quiz_card(update.effective_chat.id, quiz_id, title, questions, timer, creator_name, context, custom_image=image_file_id)
    await notify_owner_quiz_created(user, quiz_id, title, len(questions), timer, context)
    context.user_data.clear()
    return ConversationHandler.END


async def cancel_conversation(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("❌ Quiz creation cancel kar diya gaya hai.")
    return ConversationHandler.END


# ---------------------- BULK TEXT / FILE PARSER ----------------------

async def handle_text_or_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """User ke text ya .txt file se directly quiz banana (sirf Private chat me!)"""
    # Group me galti se text/file aane par quiz nahi banega
    if update.effective_chat.type != "private":
        return

    raw_text = ""

    if update.message.document:
        doc = update.message.document
        if doc.file_name and doc.file_name.lower().endswith((".txt", ".text")):
            file = await doc.get_file()
            byte_content = await file.download_as_bytearray()
            raw_text = byte_content.decode("utf-8", errors="ignore")
        else:
            return
    elif update.message.text:
        raw_text = update.message.text

    if not raw_text or len(raw_text.strip()) < 10:
        return

    questions = parse_questions_from_text(raw_text)
    if not questions:
        return

    user = update.effective_user
    await db.register_user(user.id, user.username, user.first_name)

    first_q_preview = questions[0]["question"][:30].strip()
    title = f"{first_q_preview}..." if len(questions) > 1 else questions[0]["question"][:40]

    quiz_id = await db.create_quiz(
        creator_id=user.id,
        title=title,
        questions=questions,
        timer=config.DEFAULT_QUESTION_TIMER,
        creator_name=user.first_name or user.username or ""
    )

    await send_quiz_card(update.effective_chat.id, quiz_id, title, questions, config.DEFAULT_QUESTION_TIMER, user.first_name or user.username or "User", context)
    await notify_owner_quiz_created(user, quiz_id, title, len(questions), config.DEFAULT_QUESTION_TIMER, context)


async def notify_owner_quiz_created(user, quiz_id: str, title: str, question_count: int, timer: int, context: ContextTypes.DEFAULT_TYPE):
    """Naya quiz create hone par Owner (Mahi 💖) ko instant alert bhejna"""
    if not config.OWNER_ID:
        return
    try:
        user_total_quizzes = await db.get_user_quiz_count(user.id)
        uname = f"@{user.username}" if user.username else "`Koi Username Nahi`"
        now_str = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
        msg = (
            f"╭━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╮\n"
            f"   🎉 **NAYA QUIZ BAN GAYA HAI!** 🎀\n"
            f"╰━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╯\n\n"
            f"👑 **Banane Wala (Creator):**\n"
            f"   • Naam: **{user.first_name or 'User'}**\n"
            f"   • Username: {uname}\n"
            f"   • User ID: `{user.id}`\n"
            f"   • 📊 Total Quizzes: Is user ne ab tak **{user_total_quizzes}** quizzes banaye hain!\n\n"
            f"📝 **Quiz Details:**\n"
            f"   • Title: **{title}**\n"
            f"   • Quiz ID: `{quiz_id}`\n"
            f"   • Total Sawal: **{question_count}** Questions\n"
            f"   • Timer: **{timer}s** har sawal ke liye\n"
            f"   • Khelne Ka Command: `/play_{quiz_id}`\n\n"
            f"🕒 **Time:** `{now_str}`\n"
            f"───────────────────────\n"
            f"Bot active aur smoothly kaam kar raha hai. ✨"
        )
        await context.bot.send_message(
            chat_id=config.OWNER_ID,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        logger.error(f"Failed to notify owner of new quiz: {e}")


# ---------------------- QUIZ INFO CARD ----------------------

async def send_quiz_card(chat_id, quiz_id, title, questions, timer, creator_name, context, custom_image=None):
    """Sundar Photo/Poster Quiz Info Card with Start, Group, Share buttons"""
    bot_username = (await context.bot.get_me()).username
    total_q = len(questions) if isinstance(questions, list) else 0
    plays_count = await db.get_quiz_play_count(quiz_id)

    card_text = (
        f"🎉 **Quiz Created!**\n\n"
        f"📜 **Name:** {title}\n"
        f"❓ **Questions:** {total_q}\n"
        f"⏱️ **Timer:** {timer}s\n"
        f"👥 **Played:** {plays_count} times\n"
        f"🆔 **ID:** `{quiz_id}`\n"
        f"👤 **Creator:** {creator_name}"
    )

    keyboard = [
        [
            InlineKeyboardButton("▶️ Start Quiz", callback_data=f"sq_{quiz_id}"),
            InlineKeyboardButton("👥 Play in Group", url=f"https://t.me/{bot_username}?startgroup=play_{quiz_id}"),
        ],
        [InlineKeyboardButton("🔗 Share Quiz", switch_inline_query=f"play_{quiz_id}")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    # Image priority: custom_image > saved image_file_id in DB > auto-generate banner
    photo_to_send = custom_image
    if not photo_to_send:
        quiz_data = await db.get_quiz(quiz_id)
        if quiz_data and quiz_data.get("image_file_id"):
            photo_to_send = quiz_data["image_file_id"]

    try:
        if photo_to_send:
            await context.bot.send_photo(
                chat_id=chat_id,
                photo=photo_to_send,
                caption=card_text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=reply_markup
            )
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                text=card_text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=reply_markup
            )
    except Exception as e:
        logger.error(f"Error sending photo card: {e}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=card_text,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=reply_markup
        )


# ---------------------- QUIZ EDIT SYSTEM ----------------------

async def edit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/edit QUIZID - Quiz edit menu open karna (sirf Private chat me)"""
    if update.effective_chat.type != "private":
        bot_username = (await context.bot.get_me()).username
        quiz_id = context.args[0].strip() if context.args else ""
        link = f"https://t.me/{bot_username}?start=edit_{quiz_id}" if quiz_id else f"https://t.me/{bot_username}"
        keyboard = [[InlineKeyboardButton("✏️ Private Me Edit Karein 🎀", url=link)]]
        await update.message.reply_text(
            "Arey re! 🥺 Quiz edit group me nahi karte ji! Mujhe **Private (DM) me /edit bhejo na**! 💖",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return ConversationHandler.END

    if not context.args or not context.args[0].strip():
        await update.message.reply_text("Usage: `/edit QUIZ_ID`", parse_mode=ParseMode.MARKDOWN)
        return ConversationHandler.END

    quiz_id = context.args[0].strip()
    quiz = await db.get_quiz(quiz_id)

    if not quiz:
        await update.message.reply_text("❌ Quiz ID nahi mili.")
        return ConversationHandler.END

    context.user_data["edit_quiz_id"] = quiz_id
    msg = await send_edit_menu_msg(update.effective_chat.id, quiz, context)
    context.user_data["edit_menu_msg_id"] = msg.message_id
    return EDIT_MENU


def build_edit_menu_text(quiz, status_line=""):
    """Edit menu ka text build karna"""
    quiz_id = quiz.get("quiz_id", "?")
    title = quiz.get("title", "Quiz")
    timer = quiz.get("timer_seconds", 20)
    questions = quiz.get("questions", [])

    text = f"✏️ **Quiz Edit Menu**\n\n"
    if status_line:
        text += f"{status_line}\n\n"
    text += (
        f"• **Title:** {title}\n"
        f"• **Questions:** {len(questions)}\n"
        f"• **Timer:** {timer}s\n"
        f"• **Quiz ID:** `{quiz_id}`\n\n"
        f"Neeche se option select karein:"
    )
    return text


def build_edit_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 Edit Title", callback_data="edit_name"),
         InlineKeyboardButton("⏱️ Edit Timer", callback_data="edit_timer")],
        [InlineKeyboardButton("🖼️ Change Cover", callback_data="edit_photo"),
         InlineKeyboardButton("📄 Export .txt", callback_data="edit_export_txt")],
        [InlineKeyboardButton("➕ Add Questions", callback_data="edit_add_q"),
         InlineKeyboardButton("🗑️ Remove Questions", callback_data="edit_remove_q")],
        [InlineKeyboardButton("✅ Done & Save", callback_data="edit_done")],
    ])


async def send_edit_menu_msg(chat_id, quiz, context, status_line=""):
    """Naya edit menu message bhejna"""
    return await context.bot.send_message(
        chat_id=chat_id,
        text=build_edit_menu_text(quiz, status_line),
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=build_edit_keyboard()
    )


async def update_edit_menu(chat_id, msg_id, quiz, context, status_line=""):
    """Existing edit menu message ko update karna (naya message nahi)"""
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=msg_id,
            text=build_edit_menu_text(quiz, status_line),
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=build_edit_keyboard()
        )
    except Exception:
        pass


async def edit_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Edit menu ke buttons"""
    query = update.callback_query
    await query.answer()
    data = query.data
    quiz_id = context.user_data.get("edit_quiz_id")

    if not quiz_id:
        await query.message.edit_text("❌ Session expire. `/edit QUIZ_ID` dobara chalayein.")
        return ConversationHandler.END

    if data == "edit_name":
        await query.message.edit_text(
            "📝 **Naya Quiz Name bhejiye:**",
            parse_mode=ParseMode.MARKDOWN
        )
        return EDIT_NAME_INPUT

    elif data == "edit_timer":
        await query.message.edit_text(
            "⏱️ **Naya Timer (seconds) bhejiye:**\n(5 se 300 ke beech)",
            parse_mode=ParseMode.MARKDOWN
        )
        return EDIT_TIMER_INPUT

    elif data == "edit_photo":
        await query.message.reply_text(
            "🖼️ **Quiz Ki Nayi Photo / Poster Bhejo:** 🎀\n\n"
            "• Apni gallery se koi bhi pyari si **Photo** bhej dijiye!\n"
            "• Agar custom photo hata kar default HD poster lagana hai, toh **`/remove_photo`** likhein.\n"
            "• Cancel karne ke liye **`/cancel`** likhein.",
            parse_mode=ParseMode.MARKDOWN
        )
        return EDIT_PHOTO_INPUT

    elif data == "edit_add_q":
        await query.message.edit_text(
            "➕ **Questions bhejiye** (text paste ya .txt file)\n\nJab ho jaye `/done` dabayein.",
            parse_mode=ParseMode.MARKDOWN
        )
        context.user_data["edit_new_questions"] = []
        return EDIT_ADD_Q_INPUT

    elif data == "edit_remove_q":
        quiz = await db.get_quiz(quiz_id)
        questions = quiz.get("questions", [])
        if not questions:
            await update_edit_menu(query.message.chat_id, query.message.message_id, quiz, context, "⚠️ Koi question nahi hai")
            return EDIT_MENU

        q_list = ""
        for i, q in enumerate(questions[:30], 1):
            q_text = (q.get("question_text") or q.get("question", ""))[:50]
            q_list += f"`{i}.` {q_text}...\n"

        await query.message.edit_text(
            f"🗑️ **Kaunsa hatana hai?**\n\n{q_list}\n"
            f"Number bhejiye: `3` ya `1,3,5` ya `2-5`",
            parse_mode=ParseMode.MARKDOWN
        )
        return EDIT_REMOVE_Q_INPUT

    elif data == "edit_export_txt":
        quiz = await db.get_quiz(quiz_id)
        questions = quiz.get("questions", [])
        if not questions:
            await update_edit_menu(query.message.chat_id, query.message.message_id, quiz, context, "⚠️ Quiz khali hai")
            return EDIT_MENU

        txt = ""
        for q in questions:
            q_text = q.get("question_text") or q.get("question", "")
            options = q.get("options", [])
            correct_idx = q.get("correct_option_id", q.get("correct_option_index", 0))
            explanation = q.get("explanation", "")
            txt += f"{q_text}\n"
            for j, opt in enumerate(options):
                txt += f"{opt}{' ✅' if j == correct_idx else ''}\n"
            if explanation:
                txt += f"Ex:- {explanation}\n"
            txt += "\n"

        bio = io.BytesIO(txt.encode("utf-8"))
        bio.name = f"quiz_{quiz_id}.txt"
        await context.bot.send_document(chat_id=query.message.chat_id, document=bio,
            caption=f"📄 {quiz.get('title', 'Quiz')} ({len(questions)} Qs)")

        await update_edit_menu(query.message.chat_id, query.message.message_id, quiz, context, "✅ File export ho gayi")
        return EDIT_MENU

    elif data == "edit_done":
        quiz = await db.get_quiz(quiz_id)
        title = quiz.get("title", "Quiz")
        timer = quiz.get("timer_seconds", 20)
        questions = quiz.get("questions", [])

        try:
            await query.message.delete()
        except Exception:
            pass

        await query.message.reply_text("✅ Saare changes save ho gaye hain!")
        await send_quiz_card(
            query.message.chat_id,
            quiz_id,
            title,
            questions,
            timer,
            quiz.get("creator_name", "MAHI 💖"),
            context
        )
        context.user_data.clear()
        return ConversationHandler.END


async def edit_photo_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    quiz_id = context.user_data.get("edit_quiz_id")
    if not quiz_id:
        return ConversationHandler.END

    status = ""
    if update.message.photo:
        file_id = update.message.photo[-1].file_id
        await db.update_quiz_image(quiz_id, file_id)
        status = "✅ Nayi photo poster set ho gayi!"
    elif update.message.text and "/remove_photo" in update.message.text:
        await db.update_quiz_image(quiz_id, None)
        status = "✅ Custom photo hata di, ab default HD banner lagega!"
    else:
        await update.message.reply_text("Arey re! Photo bhejo na ji, ya cancel karne ke liye `/cancel` likho 🥺")
        return EDIT_PHOTO_INPUT

    quiz = await db.get_quiz(quiz_id)
    menu_msg_id = context.user_data.get("edit_menu_msg_id")
    await update_edit_menu(update.effective_chat.id, menu_msg_id, quiz, context, status_line=status)
    await update.message.reply_text("🎉 **Dekho aapka naya Quiz Card kaisa lag raha hai:** 👇")
    await send_quiz_card(
        update.effective_chat.id,
        quiz_id,
        quiz["title"],
        quiz.get("questions", []),
        quiz.get("timer_seconds", 20),
        quiz.get("creator_name", "MAHI 💖"),
        context
    )
    return EDIT_MENU


async def edit_name_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()
    quiz_id = context.user_data.get("edit_quiz_id")
    chat_id = update.effective_chat.id

    await db.update_quiz_title(quiz_id, new_name)

    # User ka message delete karo (clean rakhne ke liye)
    try:
        await update.message.delete()
    except Exception:
        pass

    quiz = await db.get_quiz(quiz_id)
    context.user_data["edit_quiz"] = quiz
    msg = await send_edit_menu_msg(chat_id, quiz, context, f"✅ Name changed: {new_name}")
    context.user_data["edit_menu_msg_id"] = msg.message_id
    return EDIT_MENU


async def edit_timer_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    quiz_id = context.user_data.get("edit_quiz_id")
    chat_id = update.effective_chat.id

    if not text.isdigit() or not (5 <= int(text) <= 300):
        await update.message.reply_text("❌ 5 se 300 ke beech number dalein:")
        return EDIT_TIMER_INPUT

    new_timer = int(text)
    await db.update_quiz_timer(quiz_id, new_timer)

    try:
        await update.message.delete()
    except Exception:
        pass

    quiz = await db.get_quiz(quiz_id)
    msg = await send_edit_menu_msg(chat_id, quiz, context, f"✅ Timer changed: {new_timer}s")
    context.user_data["edit_menu_msg_id"] = msg.message_id
    return EDIT_MENU


async def edit_add_q_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.text and update.message.text.strip() == "/done":
        return await edit_add_q_done(update, context)

    raw_text = update.message.text or ""
    parsed = parse_questions_from_text(raw_text) if raw_text else []

    if parsed:
        context.user_data.setdefault("edit_new_questions", []).extend(parsed)
        total = len(context.user_data["edit_new_questions"])
        await update.message.reply_text(f"✅ {len(parsed)} Qs added (Total new: {total}). Aur bhejiye ya `/done`")
    return EDIT_ADD_Q_INPUT


async def edit_add_q_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if doc.file_name and doc.file_name.lower().endswith((".txt", ".text")):
        file = await doc.get_file()
        byte_content = await file.download_as_bytearray()
        raw_text = byte_content.decode("utf-8", errors="ignore")
        parsed = parse_questions_from_text(raw_text)
        if parsed:
            context.user_data.setdefault("edit_new_questions", []).extend(parsed)
            total = len(context.user_data["edit_new_questions"])
            await update.message.reply_text(f"✅ File se {len(parsed)} Qs added (Total: {total}). `/done`")
    return EDIT_ADD_Q_INPUT


async def edit_add_q_done_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return await edit_add_q_done(update, context)


async def edit_add_q_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    quiz_id = context.user_data.get("edit_quiz_id")
    new_qs = context.user_data.get("edit_new_questions", [])
    chat_id = update.effective_chat.id

    status = "⚠️ Koi naya question nahi mila"
    if new_qs:
        quiz = await db.get_quiz(quiz_id)
        existing = quiz.get("questions", [])
        all_q = existing + new_qs
        await db.update_quiz_questions(quiz_id, all_q)
        status = f"✅ {len(new_qs)} questions add huye (Total: {len(all_q)})"

    context.user_data.pop("edit_new_questions", None)
    quiz = await db.get_quiz(quiz_id)
    msg = await send_edit_menu_msg(chat_id, quiz, context, status)
    context.user_data["edit_menu_msg_id"] = msg.message_id
    return EDIT_MENU


async def edit_remove_q_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    quiz_id = context.user_data.get("edit_quiz_id")
    chat_id = update.effective_chat.id

    quiz = await db.get_quiz(quiz_id)
    questions = quiz.get("questions", [])
    total = len(questions)

    to_remove = set()
    for part in text.replace(" ", "").split(","):
        if "-" in part:
            try:
                s, e = part.split("-", 1)
                for n in range(int(s), int(e) + 1):
                    if 1 <= n <= total:
                        to_remove.add(n - 1)
            except ValueError:
                pass
        elif part.isdigit():
            n = int(part)
            if 1 <= n <= total:
                to_remove.add(n - 1)

    if not to_remove:
        await update.message.reply_text("❌ Valid number dalein ya `/cancel`")
        return EDIT_REMOVE_Q_INPUT

    new_questions = [q for i, q in enumerate(questions) if i not in to_remove]
    await db.update_quiz_questions(quiz_id, new_questions)

    try:
        await update.message.delete()
    except Exception:
        pass

    quiz = await db.get_quiz(quiz_id)
    msg = await send_edit_menu_msg(chat_id, quiz, context, f"✅ {len(to_remove)} question(s) removed")
    context.user_data["edit_menu_msg_id"] = msg.message_id
    return EDIT_MENU


# ---------------------- PLAY QUIZ / LIVE ENGINE ----------------------

async def list_quizzes_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private" and not await is_group_admin(update, context):
        return
    quizzes = await db.get_all_quizzes(limit=10)
    if not quizzes:
        msg = "Abhi koi quiz available nahi hai. `/newquiz` se pehla quiz banayein!"
        if update.callback_query:
            await update.callback_query.message.reply_text(msg)
        else:
            await update.message.reply_text(msg)
        return

    buttons = []
    for q in quizzes:
        buttons.append([
            InlineKeyboardButton(
                f"🎯 {q['title'][:30]} ({q['total_questions']} Qs)",
                callback_data=f"sq_{q['quiz_id']}"
            )
        ])

    reply_markup = InlineKeyboardMarkup(buttons)
    text = "📚 **Neeche se Quiz chunein:**"

    if update.callback_query:
        await update.callback_query.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, reply_markup=reply_markup)


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    if data == "list_quizzes":
        await list_quizzes_command(update, context)
    elif data == "create_quiz_info":
        await query.message.reply_text(
            "➕ `/newquiz` command bhejiye ya directly questions paste / `.txt` file bhej dijiye!"
        )
    elif data == "show_leaderboard":
        await leaderboard_command(update, context)
    elif data == "show_help":
        await help_command(update, context)
    elif data.startswith("sq_"):
        quiz_id = data[3:]
        chat = update.effective_chat
        if chat.type != "private":
            if not await is_group_admin(update, context):
                return
            await send_group_timer_prompt(quiz_id, chat.id, context)
        else:
            await start_quiz_session(quiz_id, chat.id, context, starter_user=update.effective_user)
    elif data.startswith("gt_"):
        if update.effective_chat.type != "private" and not await is_group_admin(update, context):
            return
        parts = data.split("_", 2)
        if len(parts) == 3 and parts[2].isdigit():
            quiz_id = parts[1]
            selected_timer = int(parts[2])
            try:
                await query.message.delete()
            except Exception:
                pass
            await start_quiz_session(
                quiz_id,
                update.effective_chat.id,
                context,
                starter_user=query.from_user,
                override_timer=selected_timer
            )


async def send_group_timer_prompt(quiz_id: str, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    """Group me quiz start karne se pehle timer selection buttons dikhana"""
    quiz = await db.get_quiz(quiz_id)
    if not quiz or not quiz.get("questions"):
        await context.bot.send_message(chat_id=chat_id, text="❌ Quiz nahi mila ya khali hai.")
        return

    default_t = quiz.get("timer_seconds", 20)
    keyboard = [
        [
            InlineKeyboardButton("10s", callback_data=f"gt_{quiz_id}_10"),
            InlineKeyboardButton("15s", callback_data=f"gt_{quiz_id}_15"),
            InlineKeyboardButton("20s", callback_data=f"gt_{quiz_id}_20"),
        ],
        [
            InlineKeyboardButton("25s", callback_data=f"gt_{quiz_id}_25"),
            InlineKeyboardButton("30s", callback_data=f"gt_{quiz_id}_30"),
            InlineKeyboardButton("40s", callback_data=f"gt_{quiz_id}_40"),
        ],
        [
            InlineKeyboardButton(f"⏭️ Quiz default ({default_t}s)", callback_data=f"gt_{quiz_id}_{default_t}")
        ]
    ]
    await context.bot.send_message(
        chat_id=chat_id,
        text="⏱️ **Timer per question?**\n\nSelect a time — Quiz will start automatically after selection.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def play_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type != "private" and not await is_group_admin(update, context):
        return
    text = update.message.text
    parts = text.split("_", 1)
    if len(parts) > 1 and parts[1].strip():
        quiz_id = parts[1].split("@")[0].strip()
        if chat.type != "private":
            await send_group_timer_prompt(quiz_id, chat.id, context)
        else:
            await start_quiz_session(quiz_id, chat.id, context, starter_user=update.effective_user)
    else:
        await list_quizzes_command(update, context)


async def start_quiz_session(quiz_id: str, chat_id: int, context: ContextTypes.DEFAULT_TYPE, starter_user=None, override_timer: Optional[int] = None):
    quiz = await db.get_quiz(quiz_id)

    if not quiz or not quiz.get("questions"):
        await context.bot.send_message(chat_id=chat_id, text="❌ Quiz nahi mila ya khali hai.")
        return

    questions = quiz["questions"]
    timer = override_timer if override_timer is not None else quiz.get("timer_seconds", 20)

    # 1. Record Quiz Play and Alert Owner
    starter_id = starter_user.id if starter_user else 0
    starter_name = starter_user.first_name if starter_user else "User"
    starter_username = starter_user.username if starter_user else None

    chat_title = "Private DM"
    chat_type = "private"
    try:
        chat = await context.bot.get_chat(chat_id)
        chat_title = chat.title if chat.title else (starter_name or "Private DM")
        chat_type = chat.type
    except Exception:
        pass

    try:
        await db.record_quiz_play(
            quiz_id=quiz_id,
            quiz_title=quiz["title"],
            chat_id=chat_id,
            chat_title=chat_title,
            chat_type=chat_type,
            starter_id=starter_id,
            starter_name=starter_name,
            starter_username=starter_username
        )
    except Exception as e:
        logger.error(f"Error recording quiz play: {e}")

    if config.OWNER_ID:
        try:
            total_plays = await db.get_quiz_play_count(quiz_id)
            uname_str = f"@{starter_username}" if starter_username else "`Koi Username Nahi`"
            place_icon = "👥 Group" if chat_type in ["group", "supergroup"] else "👤 Private DM"
            now_str = datetime.datetime.now().strftime("%d %b %Y, %I:%M %p")
            creator_uname = f" (ID: `{quiz.get('user_id', 'N/A')}`)"

            owner_alert = (
                f"╭━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╮\n"
                f"   🚀 **QUIZ PLAY / SHARE HUA!** 🎯\n"
                f"╰━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╯\n\n"
                f"📚 **Quiz Title:** **{quiz['title']}**\n"
                f"🆔 **Quiz ID:** `{quiz_id}`\n"
                f"👑 **Creator:** {quiz.get('creator_name', 'Mahi')}{creator_uname}\n\n"
                f"📍 **Kahan Play Hua:**\n"
                f"   • {place_icon}: **{chat_title}**\n"
                f"   • Chat ID: `{chat_id}`\n"
                f"   • Started by: **{starter_name}** ({uname_str})\n\n"
                f"🔥 **Is Quiz Ka Total Plays:** `{total_plays}` baar\n"
                f"🕒 **Time:** `{now_str}`\n"
                f"───────────────────────\n"
                f"Quiz session successfully start ho gaya. ✨"
            )
            await context.bot.send_message(
                chat_id=config.OWNER_ID,
                text=owner_alert,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception as e:
            logger.error(f"Error notifying owner about quiz play: {e}")

    active_sessions[chat_id] = {
        "quiz_id": quiz_id,
        "title": quiz["title"],
        "timer": timer,
        "questions": questions,
        "starter_id": starter_id,
        "current_index": 0,
        "scores": {},           # user_id -> correct count
        "wrong": {},            # user_id -> wrong count
        "user_names": {},       # user_id -> first_name
        "start_time": {},       # user_id -> first answer timestamp
        "last_answer_time": {}, # user_id -> last answer timestamp
        "active_poll_id": None,
    }

    await context.bot.send_message(
        chat_id=chat_id,
        text=(
            f"╭━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╮\n"
            f"    **𝐐𝐔𝐈𝐙 𝐒𝐇𝐔𝐑𝐔 𝐇𝐎 𝐑𝐀𝐇𝐀 𝐇𝐀𝐈** \n"
            f"╰━━━━━━━ ∙ʚ♡ɞ∙ ━━━━━━━╯\n\n"
            f"📖 **Quiz:** 📚 {quiz['title']}\n"
            f"🔢 **Questions:** {len(questions)} Sawal\n"
            f"⏱️ **Timer:** {timer}s har sawal ke liye\n"
            f"👑 **Creator:** {quiz.get('creator_name', 'Mahi')} 💖\n\n"
            f"───────────────────────\n"
            f" Jaldi jaldi tayyar ho jao sab...\n"
            f"🏃‍♀️💨 **3... 2... 1... GO!** 🎯✨"
        ),
        parse_mode=ParseMode.MARKDOWN
    )
    await asyncio.sleep(2)
    await send_next_question(chat_id, context)


async def send_next_question(chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    try:
        session = active_sessions.get(chat_id)
        if not session or session.get("paused"):
            return

        idx = session["current_index"]
        questions = session["questions"]

        if idx >= len(questions):
            await finish_quiz_session(chat_id, context)
            return

        q = questions[idx]
        if isinstance(q, str):
            try:
                import json
                q = json.loads(q)
            except Exception:
                q = {"question_text": q, "options": ["A", "B"], "correct_option_id": 0}

        timer = session.get("timer", 20)

        # Get question text and options
        q_text = str(q.get("question_text") or q.get("question") or "Question")
        raw_options = q.get("options", [])
        if isinstance(raw_options, str):
            try:
                import json
                raw_options = json.loads(raw_options)
            except Exception:
                raw_options = [raw_options]

        options = [str(opt) for opt in raw_options]

        # Safe correct index parsing
        raw_correct = q.get("correct_option_id")
        if raw_correct is None:
            raw_correct = q.get("correct_option_index", 0)
        try:
            correct_idx = int(raw_correct)
        except (ValueError, TypeError):
            correct_idx = 0

        explanation = str(q.get("explanation") or "")

        # Clean explanation if accidentally saved inside options in older quizzes
        filtered_options = []
        for opt in options:
            if is_exp_line(opt):
                if not explanation:
                    explanation = extract_exp_text(opt)
            else:
                filtered_options.append(opt)
        options = filtered_options

        # Ensure correct_idx is within bounds
        if not (0 <= correct_idx < len(options)):
            correct_idx = 0

        # Native Telegram Quiz Poll only (no image card)
        total_q = len(questions)
        clean_q_text = re.sub(r'^(?:[Qq](?:uestion)?\.?\s*\d+[\.\:\)]?\s*|\d+[\.\)]\s*)', '', q_text).strip()
        poll_question = f"[{idx+1}/{total_q}] {clean_q_text[:240]}"
        
        # A), B), C), D) prefix add karna
        option_labels = ["A", "B", "C", "D", "E", "F", "G", "H", "I", "J"]
        poll_options = []
        for i, opt in enumerate(options[:10]):
            clean_opt = re.sub(r'^(?:[A-Za-z0-9][\.\)]|\([A-Za-z0-9]\))\s*', '', opt).strip()
            label = option_labels[i] if i < len(option_labels) else str(i+1)
            poll_options.append(f"{label}) {clean_opt}"[:100])

        if len(poll_options) < 2:
            poll_options = poll_options + ["(no option)"] * (2 - len(poll_options))

        poll_msg = await context.bot.send_poll(
            chat_id=chat_id,
            question=poll_question,
            options=poll_options,
            type=Poll.QUIZ,
            correct_option_id=correct_idx,
            open_period=timer,
            is_anonymous=False,
            explanation=explanation[:200] if explanation else None,
        )

        session["active_poll_id"] = poll_msg.poll.id
        session["current_index"] += 1

        # Super-fast transition: timer khatam hote hi agla sawal turant bina delay ke
        next_when = max(5, timer - 0.5) if timer >= 10 else timer
        context.job_queue.run_once(
            quiz_timer_callback,
            when=next_when,
            chat_id=chat_id,
            name=f"qt_{chat_id}_{idx}"
        )
    except Exception as e:
        import traceback
        err_detail = traceback.format_exc()
        logger.error(f"Error in send_next_question: {err_detail}")
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"Arey re! Sawal bhejne me dikkat aa gayi 🥺:\n`{e}`\n\n*(Agar group me ho toh check karo ki bot ko **Send Polls** ki permission hai na!)*",
            parse_mode=ParseMode.MARKDOWN
        )
        active_sessions.pop(chat_id, None)


async def quiz_timer_callback(context: ContextTypes.DEFAULT_TYPE):
    chat_id = context.job.chat_id
    await send_next_question(chat_id, context)


async def handle_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    answer = update.poll_answer
    user = answer.user
    selected_option = answer.option_ids[0] if answer.option_ids else None
    now = time.time()

    for chat_id, session in active_sessions.items():
        if session.get("active_poll_id") == answer.poll_id:
            curr_idx = session["current_index"] - 1
            if 0 <= curr_idx < len(session["questions"]):
                q = session["questions"][curr_idx]
                correct_idx = q.get("correct_option_id") if "correct_option_id" in q else q.get("correct_option_index", 0)
                
                # User name save karo
                session["user_names"][user.id] = user.first_name or user.username or "User"
                
                # First answer time track karo
                if user.id not in session["start_time"]:
                    session["start_time"][user.id] = now
                session["last_answer_time"][user.id] = now
                
                if selected_option == correct_idx:
                    session["scores"][user.id] = session["scores"].get(user.id, 0) + 1
                else:
                    session["wrong"][user.id] = session["wrong"].get(user.id, 0) + 1
                
                await db.register_user(user.id, user.username, user.first_name)
            break


async def finish_quiz_session(chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    session = active_sessions.pop(chat_id, None)
    if not session:
        return

    scores = session["scores"]
    wrong = session["wrong"]
    user_names = session["user_names"]
    start_times = session["start_time"]
    last_times = session["last_answer_time"]
    quiz_id = session["quiz_id"]
    total_q = len(session["questions"])
    title = session["title"]

    # Save scores to DB
    for uid, sc in scores.items():
        await db.record_score(quiz_id, chat_id, uid, sc, total_q)

    # All users who participated
    all_users = set(list(scores.keys()) + list(wrong.keys()))

    if not all_users:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"🏁 **Quiz Completed!**\n\n📖 {title}\n\nKisi ne bhi answer nahi diya.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Build detailed stats per user
    user_stats = []
    for uid in all_users:
        correct = scores.get(uid, 0)
        wr = wrong.get(uid, 0)
        attempted = correct + wr
        skipped = total_q - attempted
        score_val = float(correct)  # Can add negative marking here
        name = user_names.get(uid, "User")
        
        # Time calculation
        if uid in start_times and uid in last_times:
            elapsed = last_times[uid] - start_times[uid]
            mins = int(elapsed // 60)
            secs = int(elapsed % 60)
            time_str = f"{mins}m {secs}s"
        else:
            time_str = "N/A"
            elapsed = 99999
        
        accuracy = (correct / total_q * 100) if total_q > 0 else 0

        user_stats.append({
            "uid": uid,
            "name": name,
            "correct": correct,
            "wrong": wr,
            "skipped": skipped,
            "score": score_val,
            "time_str": time_str,
            "elapsed": elapsed,
            "accuracy": accuracy,
        })

    # Sort by score (desc), then by time (asc)
    user_stats.sort(key=lambda x: (-x["score"], x["elapsed"]))

    # Build result card
    medals = ["🥇", "🥈", "🥉"]
    result_text = (
        f"🏆 **QUIZ COMPLETED — LEADERBOARD**\n\n"
        f"📖 **{title}** | 🔢 Questions: `{total_q}`\n"
        f"{'─' * 30}\n"
    )

    for rank, s in enumerate(user_stats[:15], start=1):
        medal = medals[rank - 1] if rank <= len(medals) else f"`{rank}.`"
        result_text += (
            f"{medal} **{s['name']}**\n"
            f"   🎯 Score: `{s['score']:.0f}` | ⏱️ Time: `{s['time_str']}` | 📊 Accuracy: `{s['accuracy']:.1f}%`\n"
            f"   ✅ Correct: `{s['correct']}` | ❌ Wrong: `{s['wrong']}` | ⏭️ Skipped: `{s['skipped']}`\n\n"
        )

    await context.bot.send_message(
        chat_id=chat_id,
        text=result_text,
        parse_mode=ParseMode.MARKDOWN
    )


# ---------------------- LEADERBOARD & ADMIN ----------------------

async def is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Check karo ki user group ka admin/owner hai ya usne ye quiz start kiya hai"""
    chat = update.effective_chat
    user_id = update.effective_user.id

    # Private chat me sab allowed
    if chat.type == "private":
        return True

    # Bot Owner / Admin list me hai
    if is_real_owner(user_id):
        return True

    # Jisne ye quiz start kiya hai wo bhi control kar sakta hai
    session = active_sessions.get(chat.id)
    if session and session.get("starter_id") == user_id:
        return True

    # Group admin/owner check
    try:
        member = await context.bot.get_chat_member(chat.id, user_id)
        return member.status in ["creator", "administrator"]
    except Exception:
        return False


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/stop - Chalu quiz ko turant band karna (sirf admin)"""
    if not await is_group_admin(update, context):
        await update.message.reply_text("Hawww! Sirf group ke admin bhaiya/didi hi /stop bol sakte hain 🥺")
        return

    chat_id = update.effective_chat.id
    session = active_sessions.get(chat_id)

    if not session:
        await update.message.reply_text("Arey re! Is group me koi quiz chal hi nahi raha hai 🥺")
        return

    # Cancel all scheduled timer jobs for this quiz
    current_jobs = context.job_queue.get_jobs_by_name(f"qt_{chat_id}")
    for job in context.job_queue.jobs():
        if job.name and job.name.startswith(f"qt_{chat_id}_"):
            job.schedule_removal()

    await update.message.reply_text("🛑 **Quiz rok diya gaya hai.**", parse_mode=ParseMode.MARKDOWN)
    await finish_quiz_session(chat_id, context)


async def pause_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/pause - Chalu quiz ko beech me rokna (sirf admin/starter)"""
    if not await is_group_admin(update, context):
        return

    chat_id = update.effective_chat.id
    session = active_sessions.get(chat_id)

    if not session:
        await update.message.reply_text("⚠️ Koi quiz chal hi nahi raha hai.")
        return

    if session.get("paused"):
        await update.message.reply_text("⏸️ Quiz pehle se hi paused hai. Resume karne ke liye /resume bhejein.")
        return

    for job in context.job_queue.jobs():
        if job.name and job.name.startswith(f"qt_{chat_id}_"):
            job.schedule_removal()

    session["paused"] = True
    await update.message.reply_text(
        "⏸️ **Quiz Pause kar diya gaya hai.**\n\nJahan ruka tha wahin se wapas start karne ke liye /resume bhejein.",
        parse_mode=ParseMode.MARKDOWN
    )


async def resume_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/resume - Paused quiz ko wahin se wapas shuru karna (sirf admin/starter)"""
    if not await is_group_admin(update, context):
        return

    chat_id = update.effective_chat.id
    session = active_sessions.get(chat_id)

    if not session:
        await update.message.reply_text("⚠️ Koi paused quiz nahi mila.")
        return

    if not session.get("paused"):
        await update.message.reply_text("▶️ Quiz pehle se hi chal raha hai.")
        return

    session["paused"] = False
    await update.message.reply_text("▶️ **Quiz wahin se Resume ho raha hai...**", parse_mode=ParseMode.MARKDOWN)
    await send_next_question(chat_id, context)


async def fast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/fast 10 - Timer kam karna (sirf admin)"""
    if not await is_group_admin(update, context):
        await update.message.reply_text("⚠️ Sirf group admin hi timer fast kar sakte hain 🥺")
        return

    chat_id = update.effective_chat.id
    session = active_sessions.get(chat_id)

    if not session:
        await update.message.reply_text("Arey re! Koi quiz chal hi nahi raha hai 🥺")
        return

    # Parse seconds from command
    new_timer = config.DEFAULT_QUESTION_TIMER
    if context.args and context.args[0].isdigit():
        new_timer = max(5, int(context.args[0]))  # Minimum 5 seconds
    else:
        new_timer = max(5, session["timer"] - 5)  # Default: 5 sec kam

    session["timer"] = new_timer
    await update.message.reply_text(
        f"⚡ **Timer updated:** `{new_timer}s` per question.",
        parse_mode=ParseMode.MARKDOWN
    )


async def slow_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/slow 30 - Timer badhaana (sirf admin)"""
    if not await is_group_admin(update, context):
        await update.message.reply_text("⚠️ Sirf group admin hi timer slow kar sakte hain 🥺")
        return

    chat_id = update.effective_chat.id
    session = active_sessions.get(chat_id)

    if not session:
        await update.message.reply_text("Arey re! Koi quiz chal hi nahi raha hai 🥺")
        return

    new_timer = config.DEFAULT_QUESTION_TIMER
    if context.args and context.args[0].isdigit():
        new_timer = min(300, int(context.args[0]))  # Maximum 5 minutes
    else:
        new_timer = min(300, session["timer"] + 5)  # Default: 5 sec zyada

    session["timer"] = new_timer
    await update.message.reply_text(
        f"⏱️ **Timer updated:** `{new_timer}s` per question.",
        parse_mode=ParseMode.MARKDOWN
    )


async def leaderboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    leaders = await db.get_leaderboard(limit=10)
    if not leaders:
        msg = "🏆 Abhi tak koi score record nahi hua."
    else:
        msg = "🏆 **Global Top Rankers:**\n\n"
        medals = ["🥇", "🥈", "🥉", "🎖️", "🎖️"]
        for i, user in enumerate(leaders, start=1):
            medal = medals[i - 1] if i <= len(medals) else "🔹"
            name = user["first_name"] or user["username"] or "Learner"
            msg += f"{medal} **{name}**: `{user['score']}` Points\n"

    if update.callback_query:
        await update.callback_query.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    else:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


# ---------------------- OWNER BROADCAST COMMANDS ----------------------

def is_real_owner(user_id: int) -> bool:
    """Strictly checks if user is the real Bot Owner (MAHI 💖)"""
    return user_id == config.OWNER_ID or user_id in config.ADMIN_IDS


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/broadcast - Owner Broadcast Help & Hub"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text("🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.", parse_mode=ParseMode.MARKDOWN)
        return

    msg_to_send = " ".join(context.args).strip()
    if not msg_to_send:
        guide = (
            "╭━━━━━ 📢 **OWNER BROADCAST & CONTROL HUB** ━━━━━╮\n"
            f"  👑 **Owner Control Panel (MAHI 💖)** 🎀\n"
            "╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
            "📢 **BROADCAST COMMANDS:**\n"
            "🏰 **1. Sirf Saare Groups Me Bhejna Ho:**\n"
            "`/broadcastgroup Aapka message yahan` (ya `/bg`)\n\n"
            "👤 **2. Sirf Private (DM) Users Ko Bhejna Ho:**\n"
            "`/broadcastprivate Aapka message yahan` (ya `/bp`)\n\n"
            "📊 **OWNER STATS & TRACKING COMMANDS:**\n"
            "👑 `/quizstats` (ya `/creators`) - Kon kitna quiz banaya dekhne ke liye\n"
            "📍 `/quizshares` (ya `/shares`) - Kahan kahan quiz khela/share hua dekhne ke liye\n"
            "🏰 `/groups` - Bot jin-jin groups me add hai unki list\n\n"
            "✨ *Example:*\n"
            "`/broadcastgroup Aaj shaam 8 baje mega quiz contest hai!`"
        )
        await update.message.reply_text(guide, parse_mode=ParseMode.MARKDOWN)
        return

    # Agar /broadcast ke aage direct message likha hai, toh private bhejo
    await broadcast_private_command(update, context)


async def broadcast_group_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/broadcastgroup <msg> - Sirf saare groups me message bhejna"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text("🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.", parse_mode=ParseMode.MARKDOWN)
        return

    msg_to_send = " ".join(context.args).strip()
    if not msg_to_send:
        await update.message.reply_text(
            "Arey re! Message toh likho na sath me 🥺:\n"
            "Usage: `/broadcastgroup Aapka message yahan`",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    status_msg = await update.message.reply_text("📢 **Saare groups me broadcast bhejna shuru kar rahi hoon...** ⏳")

    group_ids = await db.get_all_group_ids()
    if not group_ids:
        await status_msg.edit_text("Arey re! Abhi tak koi group list me nahi mila 🥺")
        return

    success_count = 0
    fail_count = 0

    for gid in group_ids:
        try:
            await context.bot.send_message(
                chat_id=gid,
                text=msg_to_send,
                parse_mode=ParseMode.MARKDOWN
            )
            success_count += 1
            await asyncio.sleep(0.05)  # Telegram rate-limit prevention
        except Exception:
            fail_count += 1

    await status_msg.edit_text(
        f"╭━━━━━ 📢 **GROUP BROADCAST DONE** ━━━━━╮\n"
        f"  🎉 **Masti Se Message Pahunch Gaya!** \n"
        f"╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
        f"✅ **Sent Successfully:** `{success_count}` Groups\n"
        f"⚠️ **Failed / Left:** `{fail_count}` Groups\n"
        f"🏰 **Total Attempted:** `{len(group_ids)}` Groups ✨",
        parse_mode=ParseMode.MARKDOWN
    )


async def broadcast_private_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/broadcastprivate <msg> - Sirf saare private users ko message bhejna"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text("🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.", parse_mode=ParseMode.MARKDOWN)
        return

    msg_to_send = " ".join(context.args).strip()
    if not msg_to_send:
        await update.message.reply_text(
            "Arey re! Message toh likho na sath me 🥺:\n"
            "Usage: `/broadcastprivate Aapka message yahan`",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    status_msg = await update.message.reply_text("📢 **Saare private users ko broadcast bhejna shuru kar rahi hoon...** ⏳")

    users = await db.get_all_users()
    if not users:
        await status_msg.edit_text("Arey re! Abhi tak koi registered user nahi mila 🥺")
        return

    success_count = 0
    fail_count = 0

    for uid in users:
        try:
            await context.bot.send_message(
                chat_id=uid,
                text=msg_to_send,
                parse_mode=ParseMode.MARKDOWN
            )
            success_count += 1
            await asyncio.sleep(0.05)  # Telegram rate-limit prevention
        except Exception:
            fail_count += 1

    await status_msg.edit_text(
        f"╭━━━━━ 📢 **PRIVATE BROADCAST DONE** ━━━━━╮\n"
        f"  🎉 **Masti Se Message Pahunch Gaya!** \n"
        f"╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
        f"✅ **Sent Successfully:** `{success_count}` Users\n"
        f"⚠️ **Blocked / Inactive:** `{fail_count}` Users\n"
        f"👤 **Total Users:** `{len(users)}` Users ✨",
        parse_mode=ParseMode.MARKDOWN
    )


# ---------------------- GROUP TRACKING & OWNER ALERT ----------------------

recently_notified_groups = set()

async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Jab bot kisi group me add ya promote ho (Group me kuch nahi bolega, sirf Owner ko batayega)"""
    result = update.my_chat_member
    if not result:
        return
    
    chat = result.chat
    new_status = result.new_chat_member.status
    old_status = result.old_chat_member.status
    from_user = result.from_user

    if chat.type in ["group", "supergroup"]:
        if old_status in ["left", "kicked"] and new_status in ["member", "administrator"]:
            await notify_owner_about_new_group(chat, from_user, context)


async def on_new_chat_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Backup check: jab bot new_chat_members me ho"""
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not msg.new_chat_members:
        return
    
    bot_id = context.bot.id
    for member in msg.new_chat_members:
        if member.id == bot_id:
            await notify_owner_about_new_group(chat, msg.from_user, context)
            break


async def notify_owner_about_new_group(chat, from_user, context):
    """Owner ko naye group ki poori details bhejna (Group me koi message nahi jayega)"""
    if chat.id in recently_notified_groups:
        return
    recently_notified_groups.add(chat.id)

    try:
        try:
            members_count = await chat.get_member_count()
        except Exception:
            members_count = "N/A"

        group_link = f"@{chat.username}" if chat.username else "Private Group (No Link)"
        if not chat.username:
            try:
                invite = await chat.export_invite_link()
                if invite:
                    group_link = invite
            except Exception:
                pass

        user_name = f"{from_user.first_name or ''} {from_user.last_name or ''}".strip() if from_user else "Unknown"
        user_handle = f"@{from_user.username}" if from_user and from_user.username else "Username nahi hai"
        user_id_str = str(from_user.id) if from_user else "N/A"

        # MongoDB me group details save karo
        await db.save_group(
            chat_id=chat.id,
            title=chat.title or "Untitled Group",
            username=chat.username,
            members_count=int(members_count) if isinstance(members_count, int) else 0,
            added_by_id=from_user.id if from_user else 0,
            added_by_name=user_name
        )

        alert_text = (
            f"╭━━━━━ 🔔 **NEW GROUP ALERT** ━━━━━╮\n"
            f"  🎉 **Bot Naye Group Me Add Hua!** \n"
            f"╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
            f"🏷️ **Group Name:** {chat.title}\n"
            f"🆔 **Group ID:** `{chat.id}`\n"
            f"👥 **Total Members:** {members_count}\n"
            f"🔗 **Group Link:** {group_link}\n\n"
            f"👤 **Kisne Add Kiya:**\n"
            f"• Naam: {user_name}\n"
            f"• Username: {user_handle}\n"
            f"• User ID: `{user_id_str}`\n\n"
            f"📅 **Waqt:** {datetime.datetime.now().strftime('%d-%m-%Y %I:%M %p')} ✨"
        )

        for admin_id in config.ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=alert_text,
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception as e:
                logger.error(f"Could not send group alert to admin {admin_id}: {e}")
    except Exception as e:
        logger.error(f"Error in notify_owner_about_new_group: {e}")


async def inline_query_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Inline query handler: jab koi @bot play_QUIZID ya @bot QUIZID search kare"""
    if not update.inline_query:
        return
    query = update.inline_query.query.strip()
    if not query:
        return

    raw_arg = query.split("@")[0].strip()
    quiz_id = raw_arg[5:] if raw_arg.startswith("play_") else raw_arg
    if not quiz_id:
        return

    quiz = await db.get_quiz(quiz_id)
    if not quiz:
        return

    bot_username = (await context.bot.get_me()).username
    title = quiz.get("title", "Quiz Contest")
    questions = quiz.get("questions", [])
    total_q = len(questions) if isinstance(questions, list) else 0
    timer = quiz.get("timer_seconds", 20)
    creator_name = quiz.get("creator_name", "MAHI 💖")
    plays_count = await db.get_quiz_play_count(quiz_id)

    card_text = (
        f"🎉 **Quiz Created!**\n\n"
        f"📜 **Name:** {title}\n"
        f"❓ **Questions:** {total_q}\n"
        f"⏱️ **Timer:** {timer}s\n"
        f"👥 **Played:** {plays_count} times\n"
        f"🆔 **ID:** `{quiz_id}`\n"
        f"👤 **Creator:** {creator_name}"
    )

    keyboard = [
        [
            InlineKeyboardButton("▶️ Start Quiz", url=f"https://t.me/{bot_username}?start=play_{quiz_id}"),
            InlineKeyboardButton("👥 Play in Group", url=f"https://t.me/{bot_username}?startgroup=play_{quiz_id}"),
        ],
        [InlineKeyboardButton("🔗 Share Quiz", switch_inline_query=f"play_{quiz_id}")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    image_file_id = quiz.get("image_file_id")
    if image_file_id:
        result = InlineQueryResultCachedPhoto(
            id=quiz_id,
            photo_file_id=image_file_id,
            title=f"🎯 Quiz: {title} ({total_q} Sawal)",
            description=f"⏱️ {timer}s | 👑 Creator: {creator_name}",
            caption=card_text,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=reply_markup
        )
    else:
        result = InlineQueryResultArticle(
            id=quiz_id,
            title=f"🎯 Quiz: {title} ({total_q} Sawal)",
            description=f"⏱️ {timer}s | 👑 Creator: {creator_name}",
            input_message_content=InputTextMessageContent(card_text, parse_mode=ParseMode.MARKDOWN),
            reply_markup=reply_markup
        )
    await update.inline_query.answer([result], cache_time=1)


async def delete_quiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/delete QUIZ_ID - Quiz ko database se permanently delete karna (Owner ya Creator)"""
    if update.effective_chat.type != "private":
        return

    if not context.args or not context.args[0].strip():
        await update.message.reply_text("Usage: `/delete QUIZ_ID`", parse_mode=ParseMode.MARKDOWN)
        return

    quiz_id = context.args[0].strip().upper()
    quiz = await db.get_quiz(quiz_id)
    if not quiz:
        await update.message.reply_text("❌ Quiz ID nahi mili.")
        return

    user_id = update.effective_user.id
    if not is_real_owner(user_id) and quiz.get("user_id") != user_id:
        await update.message.reply_text("🚫 **Access Denied!** Sirf Bot Owner ya Quiz Creator hi ise delete kar sakte hain.", parse_mode=ParseMode.MARKDOWN)
        return

    deleted = await db.delete_quiz(quiz_id)
    if deleted:
        await update.message.reply_text(
            f"🗑️ **Quiz Permanently Deleted!**\n\n"
            f"📜 **Name:** {quiz.get('title', 'Quiz')}\n"
            f"🆔 **ID:** `{quiz_id}`\n\n"
            f"Database se hamesha ke liye delete ho gaya hai.",
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        await update.message.reply_text("❌ Delete karne me error aaya.")


async def list_groups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/groups - Saare groups ki list sirf Owner/Admin ke liye"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text("🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.", parse_mode=ParseMode.MARKDOWN)
        return

    groups = await db.get_all_groups()
    if not groups:
        await update.message.reply_text("Arey re! Abhi tak koi group record nahi hua hai 🥺")
        return

    msg = f"🏰 **Bot Active Groups List ({len(groups)} Groups):** 🎀\n\n"
    for i, g in enumerate(groups[:30], 1):
        uname = f"@{g['username']}" if g.get("username") else "Private"
        msg += f"`{i}.` **{g.get('title', 'Group')}**\n"
        msg += f"   👥 Members: `{g.get('members_count', 'N/A')}` | 🔗 {uname}\n"
        msg += f"   👤 Added by: {g.get('added_by_name', 'Unknown')}\n\n"

    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


async def quizstats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/quizstats or /creators - Kisne kitne quiz banaye aur analytics (Owner Only)"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text(
            "🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    total_quizzes = await db.get_total_quizzes_count()
    total_plays = await db.get_total_plays_count()
    creators = await db.get_top_creators(limit=25)

    msg = (
        f"╭━━━━━ 📊 **QUIZ CREATORS & STATS** ━━━━━╮\n"
        f"   👑 **Hamara Owner Analytics Hub** 🎀\n"
        f"╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
        f"🌟 **Total Quizzes Bane:** `{total_quizzes}` Quizzes\n"
        f"🎯 **Total Khele Gaye (Plays):** `{total_plays}` Baar\n"
        f"👥 **Total Active Creators:** `{len(creators)}` Creators\n\n"
        f"🏆 **KISNE KITNE QUIZ BANAYE (Ranking):**\n"
        f"───────────────────────\n"
    )

    if not creators:
        msg += "Arey re! Abhi tak kisi ne koi quiz nahi banaya 🥺"
    else:
        for i, c in enumerate(creators, 1):
            name = c.get("creator_name") or "User"
            uname = f"(@{c['username']})" if c.get("username") else ""
            count = c.get("quiz_count", 0)
            last_date = c.get("latest_quiz_date", "N/A")
            msg += (
                f"`{i}.` 👤 **{name}** {uname}\n"
                f"   • Quizzes: **{count} Banaye** 📝\n"
                f"   • User ID: `{c['_id']}`\n"
                f"   • Aakhiri Quiz: `{last_date}`\n\n"
            )

    msg += "───────────────────────\n"
    msg += "💡 *Kahan kahan share hue dekhne ke liye:* `/quizshares` 🚀"
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


async def quizshares_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/quizshares or /shares - Kahan kahan quiz khela/share hua (Owner Only)"""
    user_id = update.effective_user.id
    if not is_real_owner(user_id):
        await update.message.reply_text(
            "🚫 **Access Denied!**\n\n⚠️ Yeh command sirf **Bot Owner (MAHI)** ke liye hai.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    recent_plays = await db.get_recent_quiz_plays(limit=20)

    msg = (
        f"╭━━━━━ 📍 **QUIZ SHARES & PLAYS** ━━━━━╮\n"
        f"   🚀 **Kahan Kahan Quiz Khela Gaya** \n"
        f"╰━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
        f"🔍 Sabse taza **20 jagah** jahan quiz play/share hua:\n\n"
    )

    if not recent_plays:
        msg += "Arey re! Abhi tak koi play/share history record nahi hui 🥺"
    else:
        for i, p in enumerate(recent_plays, 1):
            q_title = p.get("quiz_title", "Quiz")
            q_id = p.get("quiz_id", "")
            c_title = p.get("chat_title", "Chat")
            c_type = p.get("chat_type", "chat")
            type_icon = "👥 Group" if c_type in ["group", "supergroup"] else "👤 Private DM"
            s_name = p.get("starter_name", "User")
            s_uname = f"(@{p['starter_username']})" if p.get("starter_username") else ""
            played_at = p.get("played_at", "")

            msg += (
                f"`{i}.` {type_icon}: **{c_title}**\n"
                f"   • Quiz: **{q_title}** (`{q_id}`)\n"
                f"   • By: {s_name} {s_uname}\n"
                f"   • Time: `{played_at}`\n\n"
            )

    msg += "───────────────────────\n"
    msg += "💡 *Creators ranking dekhne ke liye:* `/quizstats` 👑"
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


# ---------------------- STARTUP & MAIN ----------------------

async def keep_alive_ping(url: str):
    """Render Web Service ko free-tier sleep hone se bachane ke liye background ping loop"""
    if not url:
        return
    await asyncio.sleep(60)  # startup ke 1 min baad shuru
    while True:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(url)
                logger.info(f"Self-ping to {url} status: {resp.status_code}")
        except Exception as e:
            logger.debug(f"Self-ping notice: {e}")
        await asyncio.sleep(600)  # Har 10 minute me ping


async def post_init(application: Application):
    """Database init on startup (Render compatible)"""
    await db.init_db()
    logger.info("Database initialized successfully.")
    
    # Auto self-ping background task
    render_url = os.environ.get("RENDER_EXTERNAL_URL", "https://mahiquizbotfreefor-all.onrender.com")
    asyncio.create_task(keep_alive_ping(render_url))


def main():
    if config.BOT_TOKEN == "YOUR_BOT_TOKEN_HERE" or not config.BOT_TOKEN:
        print("ERROR: BOT_TOKEN set nahi hai!")
        return

    # Render Health Check
    threading.Thread(target=run_health_server, daemon=True).start()

    # Build Application with increased timeouts for Render free tier
    request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=40.0,
        write_timeout=40.0,
        pool_timeout=20.0,
    )
    app = Application.builder().token(config.BOT_TOKEN).request(request).post_init(post_init).build()

    # /newquiz Conversation Handler
    conv_handler = ConversationHandler(
        entry_points=[
            CommandHandler("newquiz", newquiz_start),
            CommandHandler("start", start_command),
        ],
        states={
            TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_title)],
            QUESTION_PROMPT: [
                CommandHandler("done", newquiz_finish),
                MessageHandler(filters.Document.ALL, newquiz_document),
                MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_question),
            ],
            OPTIONS_PROMPT: [MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_options)],
            CORRECT_PROMPT: [MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_correct)],
            EXPLANATION_PROMPT: [
                CommandHandler("skip", newquiz_explanation),
                MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_explanation),
            ],
            TIMER: [MessageHandler(filters.TEXT & ~filters.COMMAND, newquiz_timer)],
            PHOTO_PROMPT: [MessageHandler(filters.PHOTO | filters.TEXT, newquiz_photo)],
        },
        fallbacks=[CommandHandler("cancel", cancel_conversation)],
    )

    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("quizzes", list_quizzes_command))
    app.add_handler(CommandHandler("leaderboard", leaderboard_command))
    app.add_handler(CommandHandler(["broadcast", "boardcast"], broadcast_command))
    app.add_handler(CommandHandler(["broadcastgroup", "broadcastgroups", "boardcastgroup", "bg"], broadcast_group_command))
    app.add_handler(CommandHandler(["broadcastprivate", "boardcastprivate", "bp"], broadcast_private_command))
    app.add_handler(CommandHandler("stop", stop_command))
    app.add_handler(CommandHandler("pause", pause_command))
    app.add_handler(CommandHandler("resume", resume_command))
    app.add_handler(CommandHandler("fast", fast_command))
    app.add_handler(CommandHandler("slow", slow_command))
    app.add_handler(CommandHandler("groups", list_groups_command))
    app.add_handler(CommandHandler(["delete", "del"], delete_quiz_command))
    app.add_handler(CommandHandler(["quizstats", "creators"], quizstats_command))
    app.add_handler(CommandHandler(["quizshares", "shares", "plays"], quizshares_command))
    app.add_handler(InlineQueryHandler(inline_query_handler))
    app.add_handler(conv_handler)

    # /edit Conversation Handler
    edit_conv_handler = ConversationHandler(
        entry_points=[CommandHandler("edit", edit_command)],
        states={
            EDIT_MENU: [
                CallbackQueryHandler(edit_menu_callback, pattern="^edit_"),
            ],
            EDIT_NAME_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_name_input),
            ],
            EDIT_TIMER_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_timer_input),
            ],
            EDIT_PHOTO_INPUT: [
                MessageHandler(filters.PHOTO | filters.TEXT, edit_photo_input),
            ],
            EDIT_ADD_Q_INPUT: [
                CommandHandler("done", edit_add_q_done_cmd),
                MessageHandler(filters.Document.ALL, edit_add_q_file),
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_add_q_text),
            ],
            EDIT_REMOVE_Q_INPUT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_remove_q_input),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_conversation)],
    )
    app.add_handler(edit_conv_handler)

    # /play_QUIZID
    app.add_handler(MessageHandler(filters.Regex(r"^/play_"), play_command))

    # Direct text/file -> quiz
    app.add_handler(MessageHandler(filters.Document.ALL | (filters.TEXT & ~filters.COMMAND), handle_text_or_document))

    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(PollAnswerHandler(handle_poll_answer))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_new_chat_members))

    print("🤖 Quiz Bot started successfully!")
    app.run_polling()


if __name__ == "__main__":
    main()
