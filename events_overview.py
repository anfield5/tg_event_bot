"""
/events - the list of this group's latest events with their status, date and event ID (the ID is what /deleteevent,
/reopen and the Sheets tabs use). Admins only: it is a working list, not a public board.

  /events        the 10 latest events
  /events open   only the ones that are open or in verification
"""
from telegram import Update
from telegram.ext import ContextTypes

from config import ICON_ADMIN_ONLY, ICON_CANCEL_EVENT, ICON_VERIFICATION
from db import get_connection
from hub_resolver import resolve_hub_chat_id, register_hub_command
from utils import escape_markdown, is_real_admin

EVENTS_LIST_LIMIT = 10
_STATUS = {0: ("🟢", "open"), 1: (ICON_VERIFICATION, "verification"), 2: ("✅", "closed"), -1: (ICON_CANCEL_EVENT, "canceled")}


def hub_events(hub_chat_id: str, only_open: bool = False, limit: int = EVENTS_LIST_LIMIT):
    """[(event_id, name, status, event_date)] newest first (the order the events were created in)."""
    query = "SELECT event_id, name, event_status, event_date FROM events WHERE chat_id = ?"
    if only_open:
        query += " AND event_status IN (0, 1)"
    query += " ORDER BY rowid DESC LIMIT ?"
    with get_connection() as conn:
        return conn.execute(query, (hub_chat_id, limit)).fetchall()


def build_events_text(rows, only_open: bool) -> str:
    title = "Open events" if only_open else "Latest events"
    if not rows:
        return f"*{title}*\n\nNo events yet\\." if not only_open else f"*{title}*\n\nNo open event right now\\."
    lines = [f"*{title}* \\({len(rows)}\\)", ""]
    for event_id, name, status, event_date in rows:
        icon, label = _STATUS.get(status, ("❔", str(status)))
        date = f" · {escape_markdown(event_date)}" if event_date else ""
        lines.append(f"{icon} {escape_markdown(name or '(no name)')} \\- {label}{date}\n    `{escape_markdown(event_id)}`")
    return "\n".join(lines)


@register_hub_command("events")
async def events_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    chat_id = await resolve_hub_chat_id(update, context, "events", override_chat_id)
    if chat_id is None:
        return
    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /events\\.", parse_mode="MarkdownV2")
        return
    args = [a.lower() for a in (context.args or [])]
    if args and args != ["open"]:
        await update.message.reply_text(
            "Use /events for the latest events or /events open for the open ones\\.", parse_mode="MarkdownV2")
        return
    only_open = bool(args)
    await update.message.reply_text(
        build_events_text(hub_events(chat_id, only_open), only_open), parse_mode="MarkdownV2")
