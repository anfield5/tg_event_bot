"""
/settings - owners see every value stored in bot_settings (the global ones and each hub's own) in one list: who set
it and when. It only reads; each setting is still changed by its own command (/lockbot, /hideability, /reopen,
/joinform lang, /geminimodel). Owner-only and DM-only.
"""
from telegram import Update
from telegram.ext import ContextTypes

from config import OWNER_USER_IDS
from db import get_connection, GLOBAL_SCOPE
from utils import require_owner, require_dm_only

MAX_LENGTH = 3800


def build_settings_text() -> str:
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT s.scope, s.key, s.value, s.set_by, s.set_at, g.chat_name "
            "FROM bot_settings s LEFT JOIN all_groups g ON g.chat_id = s.scope "
            "ORDER BY (s.scope = ?) DESC, s.scope, s.key", (GLOBAL_SCOPE,)).fetchall()
    if not rows:
        return "bot_settings is empty - every setting is at its default."
    lines, last_scope = [], None
    for scope, key, value, set_by, set_at, chat_name in rows:
        if scope != last_scope:
            if last_scope is not None:
                lines.append("")
            lines.append("🌐 Global" if scope == GLOBAL_SCOPE else f"💬 {chat_name or 'unknown group'} ({scope})")
            last_scope = scope
        who = f" - by {set_by}, {set_at}" if set_by or set_at else ""
        lines.append(f"  {key} = {value}{who}")
    text = "\n".join(lines)
    return text if len(text) <= MAX_LENGTH else text[:MAX_LENGTH] + "\n... (cut)"


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_owner(update, OWNER_USER_IDS):
        return
    if not await require_dm_only(update, "settings"):
        return
    await update.message.reply_text(build_settings_text())
