"""
/forgetuser <user id> - erases one person's data from THIS group (what to do when someone asks to be forgotten).
Group admins only, and only after a confirmation that says what will go:

  * their rows in the rosters of the group's events (going / not going / waitlist ..., in the group and in the chats the
    events were shared to) - so the headcounts of past events shrink by them;
  * their join-form answers and links for this group;
  * their row in the group's tracked users (/listusers) and the "left, waiting for the sheet" note.

The events themselves stay. Google Sheets are NOT touched (the EventUsers, Users and JoinForm tabs keep their rows: remove
them by hand there). Only a numeric user id is accepted - a username can change hands.
"""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from config import ICON_ADMIN_ONLY, ICON_WARNING, logger
from db import get_connection
from hub_resolver import resolve_hub_chat_id, register_hub_command
from utils import is_real_admin

YES, NO = "forgetyes_", "forgetno_"
_HUB_EVENTS = "(SELECT event_id FROM events WHERE chat_id = ?)"


def forget_counts(hub: str, user_id: str) -> dict:
    with get_connection() as conn:
        one = lambda sql, *p: conn.execute(sql, p).fetchone()[0]
        return {
            "roster": one(f"SELECT COUNT(*) FROM event_users WHERE user_id = ? AND event_id IN {_HUB_EVENTS}", user_id, hub),
            "answers": one("SELECT COUNT(*) FROM join_form_responses WHERE token IN "
                           "(SELECT token FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?)", hub, user_id),
            "links": one("SELECT COUNT(*) FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?", hub, user_id),
            "tracked": one("SELECT COUNT(*) FROM main_group_users WHERE chat_id = ? AND user_id = ?", hub, user_id)
                       + one("SELECT COUNT(*) FROM left_pending WHERE chat_id = ? AND user_id = ?", hub, user_id),
        }


def forget_apply(hub: str, user_id: str) -> dict:
    """Erases the data (see the module docstring) and returns what was counted before."""
    counts = forget_counts(hub, user_id)
    with get_connection() as conn:
        conn.execute("DELETE FROM join_form_responses WHERE token IN "
                     "(SELECT token FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?)", (hub, user_id))
        conn.execute("DELETE FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?", (hub, user_id))
        conn.execute(f"DELETE FROM event_users WHERE user_id = ? AND event_id IN {_HUB_EVENTS}", (user_id, hub))
        conn.execute("DELETE FROM main_group_users WHERE chat_id = ? AND user_id = ?", (hub, user_id))
        conn.execute("DELETE FROM left_pending WHERE chat_id = ? AND user_id = ?", (hub, user_id))
        conn.commit()
    return counts


def _summary(c: dict) -> str:
    return (f"{c['roster']} roster row(s) of events, {c['answers']} join-form answer(s) in {c['links']} link(s), "
            f"{c['tracked']} tracked-user row(s)")


@register_hub_command("forgetuser")
async def forgetuser_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    chat_id = await resolve_hub_chat_id(update, context, "forgetuser", override_chat_id)
    if chat_id is None:
        return
    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /forgetuser\\.", parse_mode="MarkdownV2")
        return
    arg = context.args[0] if context.args else ""
    if len(context.args or []) != 1 or not arg.isdigit():
        await update.message.reply_text("Usage: /forgetuser <numeric user id>   (see /listusers or /userid)")
        return
    counts = forget_counts(chat_id, arg)
    if not any(counts.values()):
        await update.message.reply_text(f"Nothing about user {arg} is stored for this group.")
        return
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Erase", callback_data=f"{YES}{chat_id}:{arg}"),
        InlineKeyboardButton("Cancel", callback_data=f"{NO}{chat_id}:{arg}"),
    ]])
    await update.message.reply_text(
        f"Erase user {arg} from this group?\n\nThis removes {_summary(counts)}.\n"
        f"The headcounts of their past events shrink by them. The events stay; Google Sheets are not touched "
        f"(EventUsers / Users / JoinForm tabs keep their rows - remove those by hand).",
        reply_markup=markup)


async def forgetuser_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """forgetyes_<hub>:<user> erases, forgetno_<hub>:<user> dismisses. Anyone can press a button, so the right is re-checked."""
    query = update.callback_query
    prefix = YES if query.data.startswith(YES) else NO
    hub, _, user_id = query.data[len(prefix):].partition(":")
    if not await is_real_admin(context.bot, hub, update.effective_user, message=query.message):
        await query.answer("⛔ Only admins can do this.", show_alert=True)
        return
    await query.answer()
    if prefix == NO:
        await query.edit_message_text("Cancelled - nothing was erased.")
        return
    counts = forget_apply(hub, user_id)
    logger.info(f"/forgetuser: user {user_id} erased from group {hub} by {update.effective_user.id}: {_summary(counts)}")
    await query.edit_message_text(f"✅ Erased user {user_id}: {_summary(counts)}.")
