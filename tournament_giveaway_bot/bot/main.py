from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Tuple

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError, Forbidden, BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import load_config
from .db import SQLiteDB, CampaignRow
from . import keyboards as KB
from .texts import prompt_heading, campaign_announcement_html, join_welcome_html
from .utils import escape, mention_html, safe_username, now_utc, to_iso, from_iso, dt_in_minutes


# ---- Conversation states (campaign setup) ----
(
    ST_TYPE,
    ST_TITLE,
    ST_DESC,
    ST_DATE,
    ST_TIME,
    ST_IMG_DECIDE,
    ST_IMG_WAIT,
    ST_JOIN_LABEL,
    ST_JOIN_LABEL_CUSTOM,
    ST_PREVIEW,
) = range(10)

# In-memory join cooldown: (campaign_id, user_id) -> last_ts (monotonic-ish seconds)
JOIN_COOLDOWN_SECONDS = 3


def job_name_for_chat(chat_id: int) -> str:
    return f"reminder:{chat_id}"


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


async def is_user_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in ("administrator", "creator")
    except TelegramError:
        return False


async def bot_can_post(bot, chat_id: int) -> Tuple[bool, str]:
    try:
        me = await bot.get_me()
        m = await bot.get_chat_member(chat_id, me.id)
        # In groups, bots may be restricted. The object exposes 'can_send_messages' etc for admins/restricted.
        # If attributes are missing, assume OK and rely on send_* errors.
        can_send = getattr(m, "can_send_messages", True)
        if can_send is False:
            return False, "Bot is not allowed to send messages in this group. Make me an admin or allow sending messages."
        return True, ""
    except Forbidden:
        return False, "I cannot access this group (was I removed?)."
    except TelegramError:
        return True, ""


def selected_group(context: ContextTypes.DEFAULT_TYPE) -> Optional[int]:
    return context.user_data.get("selected_chat_id")


async def ensure_selected_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> Optional[int]:
    chat_id = selected_group(context)
    if not chat_id:
        if update.callback_query:
            await update.callback_query.answer("Select a group first.", show_alert=True)
        return None
    return int(chat_id)


async def ensure_admin_for_selected(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    user = update.effective_user
    if not user:
        return False
    ok = await is_user_admin(context.bot, chat_id, user.id)
    if not ok:
        if update.callback_query:
            await update.callback_query.answer("Admins only.", show_alert=True)
        else:
            await update.effective_message.reply_text("Admins only.")
        return False
    return True


async def render_dashboard_text(db: SQLiteDB, chat_id: int) -> str:
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        return (
            f"<b>Group dashboard</b>\n"
            f"Chat ID: <code>{chat_id}</code>\n\n"
            f"No active campaign yet."
        )

    entrants = await db.count_entrants(camp.id)
    winners = await db.winner_count(camp.id)
    rem = await db.get_reminder(chat_id)
    rem_enabled = bool(rem and rem.is_enabled)
    next_due = from_iso(rem.next_due_at) if (rem and rem.next_due_at) else None
    next_due_txt = next_due.isoformat(timespec="minutes") + " UTC" if next_due else "—"

    return (
        f"<b>Group dashboard</b>\n"
        f"Chat ID: <code>{chat_id}</code>\n\n"
        f"<b>Campaign</b>\n"
        f"Type: <b>{escape(camp.type)}</b>\n"
        f"Title: <b>{escape(camp.title)}</b>\n"
        f"Date: {escape(camp.date)}\n"
        f"Time: {escape(camp.time)}\n"
        f"Entries: {'OPEN ✅' if camp.entries_open else 'CLOSED ⛔️'}\n"
        f"Entrants: <b>{entrants}</b>\n"
        f"Winners picked: <b>{winners}</b>\n\n"
        f"<b>Reminders</b>\n"
        f"Enabled: {'ON ✅' if rem_enabled else 'OFF ⛔️'}\n"
        f"Next due: {escape(next_due_txt)}"
    )


# ---- Core bot /start ----
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # /start in DM opens the UI; /start in group records the group and gives DM guidance.
    if update.effective_chat and update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        # Record group
        db: SQLiteDB = context.application.bot_data["db"]
        await db.upsert_group(update.effective_chat.id, update.effective_chat.title or str(update.effective_chat.id))
        await update.effective_message.reply_text(
            "I manage campaigns via DM. Admins: DM me and send /start to configure.",
        )
        return

    await update.effective_message.reply_text(
        "<i>This bot is sponsored by ODDS PvP.\n"
        "Join the community for giveaways + tournaments:\n"
        "t.me/oddspvpportal</i>\n\n"
        "<b>Tournament + Giveaway Announcer</b>\n\n"
        "Choose what you want to do:",
        reply_markup=KB.main_menu_kb(),
        parse_mode=ParseMode.HTML,
    )


# ---- Track bot being added to groups ----
async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Fires when bot is added/removed/promoted etc.
    chat = update.effective_chat
    if not chat:
        return
    if chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    # If bot is present (member/administrator), store group.
    new = update.my_chat_member.new_chat_member
    if new and new.status in ("member", "administrator"):
        db: SQLiteDB = context.application.bot_data["db"]
        await db.upsert_group(chat.id, chat.title or str(chat.id))


# ---- Menus ----
async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    data = q.data or ""
    db: SQLiteDB = context.application.bot_data["db"]

    if data == "menu:main":
        await q.answer()
        await q.edit_message_text(
            "<b>Tournament + Giveaway Announcer</b>\n\nChoose what you want to do:",
            reply_markup=KB.main_menu_kb(),
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("menu:groups"):
        await q.answer()
        # paging
        parts = data.split(":")
        page = 0
        if len(parts) == 3 and parts[2].isdigit():
            page = int(parts[2])

        page_size = 10

        # Load all known groups, then filter down to ones the admin can manage.
        all_groups = await db.list_groups(offset=0, limit=5000)
        user = q.from_user
        manageable = []
        if user:
            for gid, title in all_groups:
                if await is_user_admin(context.bot, gid, user.id):
                    manageable.append((gid, title))

        total = len(manageable)
        offset = page * page_size
        groups = manageable[offset : offset + page_size]
        has_prev = page > 0
        has_next = (offset + page_size) < total

        if not manageable:
            await q.edit_message_text(
                "<b>Groups</b>\n\nNo manageable groups found.\n\n"
                "Add me to your group, make sure you are an admin there, then come back.",
                reply_markup=KB.back_to_main_kb(),
                parse_mode=ParseMode.HTML,
            )
            return

        await q.edit_message_text(
            "<b>Select a group to manage</b>",
            reply_markup=KB.groups_kb(groups, page=page, has_prev=has_prev, has_next=has_next),
            parse_mode=ParseMode.HTML,
        )
        return


    if data.startswith("group:set:"):
        await q.answer()
        try:
            chat_id = int(data.split(":")[2])
        except Exception:
            await q.answer("Invalid group.", show_alert=True)
            return

        # Verify admin
        user = update.effective_user
        if not user:
            await q.answer("No user.", show_alert=True)
            return

        ok = await is_user_admin(context.bot, chat_id, user.id)
        if not ok:
            await q.answer("You must be an admin of that group.", show_alert=True)
            return

        context.user_data["selected_chat_id"] = chat_id
        await show_dashboard(q, context)
        return

    if data == "menu:dash":
        await q.answer()
        await show_dashboard(q, context)
        return

    await q.answer("Unknown action.", show_alert=False)


async def show_dashboard(q, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: SQLiteDB = context.application.bot_data["db"]
    chat_id = selected_group(context)
    if not chat_id:
        await q.edit_message_text("Select a group first.", reply_markup=KB.back_to_main_kb())
        return
    chat_id = int(chat_id)

    # Ensure admin again (in case permissions changed)
    u = q.from_user
    if not u or not await is_user_admin(context.bot, chat_id, u.id):
        await q.edit_message_text("Admins only.", reply_markup=KB.back_to_main_kb())
        return

    camp = await db.get_active_campaign(chat_id)
    rem = await db.get_reminder(chat_id)
    rem_enabled = bool(rem and rem.is_enabled)
    entries_open = bool(camp.entries_open) if camp else True

    txt = await render_dashboard_text(db, chat_id)
    await q.edit_message_text(
        txt,
        reply_markup=KB.group_dashboard_kb(has_campaign=bool(camp), entries_open=entries_open, reminders_enabled=rem_enabled),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# ---- Campaign setup conversation ----
async def camp_setup_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if q:
        await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return ConversationHandler.END
    if not await ensure_admin_for_selected(update, context, chat_id):
        return ConversationHandler.END

    # Start with type selection (buttons)
    context.user_data["camp_draft"] = {}
    buttons = [
        [InlineKeyboardButton("🏆 Tournament", callback_data="camptype:tournament")],
        [InlineKeyboardButton("🎁 Giveaway", callback_data="camptype:giveaway")],
        [InlineKeyboardButton("Cancel", callback_data="camp:commit:cancel")],
    ]
    await update.effective_message.reply_text(
        f"{prompt_heading('Type')}\nSelect campaign type:",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=ParseMode.HTML,
    )
    return ST_TYPE


async def camp_type_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if not q:
        return ST_TYPE
    await q.answer()
    data = q.data or ""
    if data.startswith("camptype:"):
        ctype = data.split(":")[1]
        context.user_data["camp_draft"]["type"] = ctype
        await q.edit_message_text(
            f"{prompt_heading('Title')}\nSend the campaign title.",
            parse_mode=ParseMode.HTML,
        )
        return ST_TITLE
    return ST_TYPE


async def camp_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip() if update.message else ""
    if not text:
        await update.effective_message.reply_text("Please send a title as text.")
        return ST_TITLE
    context.user_data["camp_draft"]["title"] = text
    await update.effective_message.reply_text(
        f"{prompt_heading('Description / Requirements')}\nSend the description / requirements.",
        parse_mode=ParseMode.HTML,
    )
    return ST_DESC


async def camp_desc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip() if update.message else ""
    if not text:
        await update.effective_message.reply_text("Please send the description as text.")
        return ST_DESC
    context.user_data["camp_draft"]["description"] = text
    await update.effective_message.reply_text(
        f"{prompt_heading('Date')}\nSend the date (as you want it shown).",
        parse_mode=ParseMode.HTML,
    )
    return ST_DATE


async def camp_date(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip() if update.message else ""
    if not text:
        await update.effective_message.reply_text("Please send the date as text.")
        return ST_DATE
    context.user_data["camp_draft"]["date"] = text
    await update.effective_message.reply_text(
        f"{prompt_heading('Time')}\nSend the time (as you want it shown).",
        parse_mode=ParseMode.HTML,
    )
    return ST_TIME


async def camp_time(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip() if update.message else ""
    if not text:
        await update.effective_message.reply_text("Please send the time as text.")
        return ST_TIME
    context.user_data["camp_draft"]["time"] = text

    await update.effective_message.reply_text(
        f"{prompt_heading('Image')}\nDo you want to attach an image?",
        reply_markup=KB.image_choice_kb(),
        parse_mode=ParseMode.HTML,
    )
    return ST_IMG_DECIDE


async def camp_img_decide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if not q:
        return ST_IMG_DECIDE
    await q.answer()
    if q.data == "campimg:no":
        context.user_data["camp_draft"]["photo_file_id"] = None
        await q.edit_message_text(
            f"{prompt_heading('Join label')}\nChoose the Join button label:",
            reply_markup=KB.join_label_kb(),
            parse_mode=ParseMode.HTML,
        )
        return ST_JOIN_LABEL

    if q.data == "campimg:yes":
        await q.edit_message_text(
            f"{prompt_heading('Image')}\nSend the photo now (as an image, not a file).",
            parse_mode=ParseMode.HTML,
        )
        return ST_IMG_WAIT

    return ST_IMG_DECIDE


async def camp_img_wait(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.photo:
        await update.effective_message.reply_text("Please send a photo (not a document).")
        return ST_IMG_WAIT
    # take best quality (last)
    file_id = update.message.photo[-1].file_id
    context.user_data["camp_draft"]["photo_file_id"] = file_id
    await update.effective_message.reply_text(
        f"{prompt_heading('Join label')}\nChoose the Join button label:",
        reply_markup=KB.join_label_kb(),
        parse_mode=ParseMode.HTML,
    )
    return ST_JOIN_LABEL

async def camp_img_wait_nonphoto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.effective_message.reply_text("Please send a photo (not a document).")
    return ST_IMG_WAIT



async def camp_join_label(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if not q:
        return ST_JOIN_LABEL
    await q.answer()
    data = q.data or ""
    if data == "joinlbl:tournament":
        context.user_data["camp_draft"]["join_label"] = "✅ Enter tournament"
        return await camp_show_preview(update, context, edit=True)
    if data == "joinlbl:giveaway":
        context.user_data["camp_draft"]["join_label"] = "✅ Enter giveaway"
        return await camp_show_preview(update, context, edit=True)
    if data == "joinlbl:custom":
        await q.edit_message_text(
            f"{prompt_heading('Join label')}\nSend your custom join button text.",
            parse_mode=ParseMode.HTML,
        )
        return ST_JOIN_LABEL_CUSTOM
    return ST_JOIN_LABEL


async def camp_join_label_custom(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = (update.message.text or "").strip() if update.message else ""
    if not text:
        await update.effective_message.reply_text("Please send custom label text.")
        return ST_JOIN_LABEL_CUSTOM
    # Keep label reasonable length for buttons.
    context.user_data["camp_draft"]["join_label"] = text[:48]
    return await camp_show_preview(update, context, edit=False)


async def camp_show_preview(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool) -> int:
    draft = context.user_data.get("camp_draft") or {}
    ctype = draft.get("type")
    title = draft.get("title")
    desc = draft.get("description")
    date = draft.get("date")
    time = draft.get("time")
    join_label = draft.get("join_label")
    photo_file_id = draft.get("photo_file_id")

    if not all([ctype, title, desc, date, time, join_label]):
        # Should not happen, but fail safely
        if update.callback_query:
            await update.callback_query.answer("Draft incomplete.", show_alert=True)
        return ConversationHandler.END

    text = campaign_announcement_html(ctype, title, desc, date, time)
    caption = text

    # Show preview message (as it would appear in group)
    await update.effective_message.reply_text(
        f"<b>Preview</b> (this is what will be posted to the group)",
        parse_mode=ParseMode.HTML,
    )
    if photo_file_id:
        await update.effective_message.reply_photo(
            photo=photo_file_id,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=KB.campaign_preview_kb(),
        )
    else:
        await update.effective_message.reply_text(
            caption,
            parse_mode=ParseMode.HTML,
            reply_markup=KB.campaign_preview_kb(),
            disable_web_page_preview=True,
        )
    return ST_PREVIEW


async def camp_commit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    q = update.callback_query
    if not q:
        return ConversationHandler.END
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return ConversationHandler.END
    if not await ensure_admin_for_selected(update, context, chat_id):
        return ConversationHandler.END

    action = (q.data or "").split(":")[-1]
    if action == "cancel":
        context.user_data.pop("camp_draft", None)
        await q.edit_message_text("Cancelled.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    draft = context.user_data.get("camp_draft") or {}
    # Commit to DB as active campaign (create or update)
    db: SQLiteDB = context.application.bot_data["db"]
    try:
        chat_obj = await context.bot.get_chat(chat_id)
        await db.upsert_group(chat_id, chat_obj.title or str(chat_id))
    except TelegramError:
        await db.upsert_group(chat_id, str(chat_id))

    camp = await db.upsert_active_campaign(
        chat_id=chat_id,
        fields=draft,
        created_by_admin_id=update.effective_user.id,
    )

    context.user_data.pop("camp_draft", None)

    if action == "post":
        ok = await post_campaign_to_group(context, camp)
        if ok:
            await q.edit_message_text("Posted to group ✅", parse_mode=ParseMode.HTML)
        else:
            await q.edit_message_text("Failed to post. See guidance above.", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    if action == "reminders":
        await enable_or_reschedule_reminders(context, camp.chat_id, camp.id, immediate_post=False)
        await q.edit_message_text("Reminders scheduled ✅", parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    await q.edit_message_text("Done.", parse_mode=ParseMode.HTML)
    return ConversationHandler.END


async def camp_setup_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.callback_query:
        await update.callback_query.answer()
    context.user_data.pop("camp_draft", None)
    return ConversationHandler.END


# ---- Posting ----
async def post_campaign_to_group(context: ContextTypes.DEFAULT_TYPE, camp: CampaignRow) -> bool:
    ok, reason = await bot_can_post(context.bot, camp.chat_id)
    if not ok:
        # Tell admin in DM
        try:
            await context.bot.send_message(
                chat_id=camp.created_by_admin_id,
                text=f"Cannot post to the group: {reason}",
            )
        except TelegramError:
            pass
        return False

    text = campaign_announcement_html(camp.type, camp.title, camp.description, camp.date, camp.time)
    markup = KB.join_button_kb(camp.join_label, camp.id)

    try:
        if camp.photo_file_id:
            await context.bot.send_photo(
                chat_id=camp.chat_id,
                photo=camp.photo_file_id,
                caption=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        else:
            await context.bot.send_message(
                chat_id=camp.chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
        return True
    except Forbidden:
        # bot removed or no rights
        try:
            await context.bot.send_message(
                chat_id=camp.created_by_admin_id,
                text="I could not post to the group. Make sure I am in the group and allowed to send messages (often by making me admin).",
            )
        except TelegramError:
            pass
        return False
    except BadRequest as e:
        try:
            await context.bot.send_message(
                chat_id=camp.created_by_admin_id,
                text=f"I could not post to the group (BadRequest): {e.message}",
            )
        except TelegramError:
            pass
        return False
    except TelegramError:
        return False


async def camp_post_now(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No campaign yet. Create one first.", show_alert=True)
        return

    posted = await post_campaign_to_group(context, camp)
    if posted:
        # If reminders enabled, move next_due forward
        rem = await db.get_reminder(chat_id)
        if rem and rem.is_enabled:
            next_due = to_iso(dt_in_minutes(context.application.bot_data["reminder_minutes"]))
            await db.touch_last_posted(chat_id, to_iso(now_utc()), next_due)
            await schedule_reminder_job(context.application, chat_id)
        await q.answer("Posted ✅", show_alert=False)
    else:
        await q.answer("Failed to post. Check bot permissions.", show_alert=True)

    await show_dashboard(q, context)


# ---- Reminders scheduling ----
async def schedule_reminder_job(app: Application, chat_id: int) -> None:
    db: SQLiteDB = app.bot_data["db"]
    rem = await db.get_reminder(chat_id)
    if not rem or not rem.is_enabled or not rem.next_due_at:
        # Nothing to schedule
        return

    due = from_iso(rem.next_due_at)
    if not due:
        return

    # Remove existing job with same name
    jobs = app.job_queue.get_jobs_by_name(job_name_for_chat(chat_id))
    for j in jobs:
        j.schedule_removal()

    delay = max(0.0, (due - now_utc()).total_seconds())
    app.job_queue.run_once(
        reminder_job_callback,
        when=delay,
        data={"chat_id": chat_id},
        name=job_name_for_chat(chat_id),
    )


async def enable_or_reschedule_reminders(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    campaign_id: int,
    immediate_post: bool,
) -> None:
    db: SQLiteDB = context.application.bot_data["db"]
    minutes = context.application.bot_data["reminder_minutes"]

    last_posted = to_iso(now_utc()) if immediate_post else None
    next_due = to_iso(dt_in_minutes(minutes))

    await db.set_reminder_state(
        chat_id=chat_id,
        campaign_id=campaign_id,
        is_enabled=True,
        last_posted_at=last_posted,
        next_due_at=next_due,
    )

    await schedule_reminder_job(context.application, chat_id)


async def disable_reminders(app: Application, chat_id: int) -> None:
    db: SQLiteDB = app.bot_data["db"]
    rem = await db.get_reminder(chat_id)
    if rem:
        await db.set_reminder_state(
            chat_id=chat_id,
            campaign_id=rem.campaign_id,
            is_enabled=False,
            last_posted_at=rem.last_posted_at,
            next_due_at=rem.next_due_at,
        )
    jobs = app.job_queue.get_jobs_by_name(job_name_for_chat(chat_id))
    for j in jobs:
        j.schedule_removal()


async def reminder_job_callback(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    db: SQLiteDB = app.bot_data["db"]
    chat_id = int(context.job.data["chat_id"])

    rem = await db.get_reminder(chat_id)
    if not rem or not rem.is_enabled:
        return

    camp = await db.get_active_campaign(chat_id)
    if not camp or camp.id != rem.campaign_id:
        # Campaign changed; disable reminder safely.
        await disable_reminders(app, chat_id)
        return

    # Try to post
    posted = await post_campaign_to_group(context, camp)
    if not posted:
        # Stop reminders and notify admin.
        await disable_reminders(app, chat_id)
        try:
            await context.bot.send_message(
                chat_id=camp.created_by_admin_id,
                text="Reminders stopped for this group because I couldn't post. Make sure I have permission to send messages/photos, then re-enable reminders.",
            )
        except TelegramError:
            pass
        return

    # Update next_due and reschedule
    minutes = app.bot_data["reminder_minutes"]
    next_due = to_iso(dt_in_minutes(minutes))
    await db.touch_last_posted(chat_id, to_iso(now_utc()), next_due)
    await schedule_reminder_job(app, chat_id)


async def reminders_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("Create a campaign first.", show_alert=True)
        return

    rem = await db.get_reminder(chat_id)
    if rem and rem.is_enabled:
        await disable_reminders(context.application, chat_id)
        await q.answer("Reminders OFF", show_alert=False)
    else:
        await enable_or_reschedule_reminders(context, chat_id, camp.id, immediate_post=False)
        await q.answer("Reminders ON", show_alert=False)

    await show_dashboard(q, context)


# ---- Entries open toggle ----
async def entries_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No campaign.", show_alert=True)
        return
    new_open = not bool(camp.entries_open)
    await db.set_entries_open(camp.id, new_open)
    await q.answer("Entries updated.", show_alert=False)
    await show_dashboard(q, context)


# ---- Entrants list + clear ----
async def entrants_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    try:
        page = int((q.data or "entrants:list:0").split(":")[2])
    except Exception:
        page = 0

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No campaign.", show_alert=True)
        return

    page_size = 20
    total = await db.count_entrants(camp.id)
    offset = page * page_size
    rows = await db.list_entrants(camp.id, offset=offset, limit=page_size)
    has_prev = page > 0
    has_next = (offset + page_size) < total

    lines = [f"<b>Entrants</b> ({total})\n"]
    if not rows:
        lines.append("No entrants yet.")
    else:
        for i, r in enumerate(rows, start=offset + 1):
            uname = escape(r["username"])
            lines.append(f"{i}. {uname}")

    await q.edit_message_text(
        "\n".join(lines),
        reply_markup=KB.entrants_list_kb(page=page, has_prev=has_prev, has_next=has_next),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def entrants_clear_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    await q.edit_message_text(
        "<b>Clear entrants?</b>\n\nThis removes all entrants for the current campaign.",
        reply_markup=KB.confirm_clear_kb(),
        parse_mode=ParseMode.HTML,
    )


async def entrants_clear_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No campaign.", show_alert=True)
        return

    n = await db.clear_entrants(camp.id)
    await q.edit_message_text(f"Cleared {n} entrants ✅", parse_mode=ParseMode.HTML)
    # Return to dashboard (send new message)
    rem_row = await db.get_reminder(chat_id)
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=await render_dashboard_text(db, chat_id),
        reply_markup=KB.group_dashboard_kb(
            has_campaign=True,
            entries_open=bool(camp.entries_open),
            reminders_enabled=bool(rem_row and rem_row.is_enabled),
        ),
        parse_mode=ParseMode.HTML,
    )


# ---- Pick winner ----
async def pick_winner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()
    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No campaign.", show_alert=True)
        return

    winner = await db.pick_random_winner(camp.id)
    if not winner:
        await q.answer("No eligible entrants left to pick.", show_alert=True)
        return

    winner_text = winner["username"]
    # Post in group
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"🏆 {winner_text} is the winner!",
        )
    except TelegramError:
        await q.answer("Picked winner, but I couldn't post to the group.", show_alert=True)
        return

    # DM admin confirmation (best-effort)
    try:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text=f"Winner posted in group: {winner_text}",
        )
    except TelegramError:
        pass

    await show_dashboard(q, context)


async def camp_cancel_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()

    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No active campaign to cancel.", show_alert=True)
        return

    await q.edit_message_text(
        "<b>Cancel campaign?</b>\n\n"
        "This will stop reminders and close this campaign immediately.\n"
        "Old Join buttons will no longer accept entries.",
        parse_mode=ParseMode.HTML,
        reply_markup=KB.confirm_cancel_campaign_kb(),
    )


async def camp_cancel_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    await q.answer()

    chat_id = await ensure_selected_group(update, context)
    if not chat_id:
        return
    if not await ensure_admin_for_selected(update, context, chat_id):
        return

    db: SQLiteDB = context.application.bot_data["db"]
    camp = await db.get_active_campaign(chat_id)
    if not camp:
        await q.answer("No active campaign.", show_alert=True)
        return

    # Stop reminders first
    await disable_reminders(context.application, chat_id)

    # Deactivate campaign
    await db.deactivate_active_campaign(chat_id)

    await q.edit_message_text("Campaign cancelled ✅", parse_mode=ParseMode.HTML)
    # Show refreshed dashboard
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=await render_dashboard_text(db, chat_id),
        reply_markup=KB.group_dashboard_kb(has_campaign=False, entries_open=True, reminders_enabled=False),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )

# ---- Join callback in groups ----
async def join_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if not q:
        return
    data = q.data or ""
    if not data.startswith("join:"):
        return
    # Always answer
    await q.answer()

    # Cooldown
    key = (data, q.from_user.id)
    cd = context.application.bot_data.setdefault("join_cooldown", {})
    now_ts = asyncio.get_running_loop().time()
    last = cd.get(key, 0.0)
    if now_ts - last < JOIN_COOLDOWN_SECONDS:
        await q.answer("Please wait a moment…", show_alert=False)
        return
    cd[key] = now_ts

    # Must be in a group chat context
    chat = update.effective_chat
    if not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        await q.answer("This button is only for group chats.", show_alert=True)
        return

    try:
        campaign_id = int(data.split(":")[1])
    except Exception:
        await q.answer("Invalid campaign.", show_alert=True)
        return

    db: SQLiteDB = context.application.bot_data["db"]

    # Fetch campaign by chat active campaign and check id match
    camp = await db.get_active_campaign(chat.id)
    if not camp or camp.id != campaign_id:
        await q.answer("This campaign is no longer active.", show_alert=True)
        return

    if not camp.entries_open:
        await q.answer("Entries are closed.", show_alert=True)
        return

    user = q.from_user
    username = safe_username(user.username)
    if not username:
        username = user.full_name

    inserted = await db.add_entrant(camp.id, chat.id, user.id, username)
    if not inserted:
        await q.answer("You have already entered.", show_alert=True)
        return

    mention = mention_html(user.id, user.full_name)
    welcome = join_welcome_html(camp.type, mention, camp.date)
    try:
        await context.bot.send_message(chat_id=chat.id, text=welcome, parse_mode=ParseMode.HTML)
    except TelegramError:
        # Fallback: do nothing (entrant was stored)
        pass


# ---- Startup: resume reminder jobs ----
async def resume_reminders(app: Application) -> None:
    db: SQLiteDB = app.bot_data["db"]
    rows = await db.list_enabled_reminders()
    for r in rows:
        # Only schedule if due time exists
        if r.next_due_at:
            await schedule_reminder_job(app, int(r.chat_id))


# ---- Error handler ----
async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logging.exception("Unhandled exception", exc_info=context.error)


def build_application() -> Application:
    cfg = load_config()
    setup_logging(cfg.log_level)

    db = SQLiteDB(cfg.db_path)

    async def _post_init(application: Application) -> None:
        await db.connect()
        application.bot_data["db"] = db
        application.bot_data["reminder_minutes"] = cfg.reminder_minutes
        application.bot_data["join_cooldown"] = {}
        await resume_reminders(application)

    async def _post_shutdown(application: Application) -> None:
        await db.close()

    app = (
        ApplicationBuilder()
        .token(cfg.token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    # Handlers
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER))

    app.add_handler(CallbackQueryHandler(menu_router, pattern=r"^(menu:|group:set:|menu:dash$)"))
    app.add_handler(CallbackQueryHandler(camp_post_now, pattern=r"^camp:post$"))
    app.add_handler(CallbackQueryHandler(reminders_toggle, pattern=r"^camp:reminders:toggle$"))
    app.add_handler(CallbackQueryHandler(entries_toggle, pattern=r"^camp:entries:toggle$"))
    app.add_handler(CallbackQueryHandler(entrants_list, pattern=r"^entrants:list:"))
    app.add_handler(CallbackQueryHandler(entrants_clear_prompt, pattern=r"^entrants:clear$"))
    app.add_handler(CallbackQueryHandler(entrants_clear_confirm, pattern=r"^entrants:clear:confirm$"))
    app.add_handler(CallbackQueryHandler(pick_winner, pattern=r"^winner:pick$"))
    app.add_handler(CallbackQueryHandler(camp_cancel_prompt, pattern=r"^camp:cancel$"))
    app.add_handler(CallbackQueryHandler(camp_cancel_confirm, pattern=r"^camp:cancel:confirm$"))
    # Campaign setup conversation
    conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(camp_setup_entry, pattern=r"^camp:setup$")],
        states={
            ST_TYPE: [CallbackQueryHandler(camp_type_chosen, pattern=r"^camptype:")],
            ST_TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, camp_title)],
            ST_DESC: [MessageHandler(filters.TEXT & ~filters.COMMAND, camp_desc)],
            ST_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, camp_date)],
            ST_TIME: [MessageHandler(filters.TEXT & ~filters.COMMAND, camp_time)],
            ST_IMG_DECIDE: [CallbackQueryHandler(camp_img_decide, pattern=r"^campimg:")],
            ST_IMG_WAIT: [MessageHandler(filters.PHOTO, camp_img_wait), MessageHandler(~filters.PHOTO, camp_img_wait_nonphoto)],
            ST_JOIN_LABEL: [CallbackQueryHandler(camp_join_label, pattern=r"^joinlbl:")],
            ST_JOIN_LABEL_CUSTOM: [MessageHandler(filters.TEXT & ~filters.COMMAND, camp_join_label_custom)],
            ST_PREVIEW: [CallbackQueryHandler(camp_commit, pattern=r"^camp:commit:")],
        },
        fallbacks=[
            CallbackQueryHandler(camp_setup_cancel, pattern=r"^camp:commit:cancel$"),
            CommandHandler("start", start_cmd),
        ],
        allow_reentry=True,
        name="campaign_setup",
        persistent=False,
    )
    app.add_handler(conv)

    # Join handler should run in groups
    app.add_handler(CallbackQueryHandler(join_callback, pattern=r"^join:"))

    app.add_error_handler(on_error)
    return app


def main() -> None:
    app = build_application()
    # Polling is simplest and Codespaces-friendly.
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
