"""
/geminimodel - owners choose which Gemini model translates the join form.

  /geminimodel            shows the current model and the models on offer right now, as buttons (plus "keep the current one"):
                          the newest stable Flash / Flash-Lite models (the free-tier families) - no Pro, no preview or experimental builds
  /geminimodel <model>    switches to that model by name

A model is only saved after it has answered a real (tiny) request, so a typo, a retired model or one without a free quota can never
replace a working one. Preview / experimental builds are refused even when typed.
The choice lives in bot_settings (scope `*`, key `gemini.model`, with who and when); see translator.py. Owner-only and DM-only.
"""
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import translator
from config import OWNER_USER_IDS, ICON_WARNING
from translator import TranslatorError
from utils import require_owner, require_dm_only

CALLBACK_PREFIX = "gm_"
KEEP = "gm_keep"
MAX_BUTTONS = 24
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,59}$")     # it goes into a URL path: nothing else is accepted


def _current_text() -> str:
    info = translator.get_model_info()
    who = "the built-in default" if info["is_default"] else f"chosen by {info['set_by'] or '?'} on {info['set_at'] or '?'}"
    key = "set" if translator.is_configured() else f"NOT set ({ICON_WARNING} translations are off until GEMINI_API_KEY is in the environment)"
    return f"Current model: {info['model']} ({who})\nGEMINI_API_KEY: {key}"


async def switch_model(model: str, by_user_id) -> str:
    """Tries `model`; -> the sentence to show the owner (the old model stays unless the new one answers)."""
    current = translator.get_model()
    if not _MODEL_ID.match(model or ""):
        return f"{ICON_WARNING} '{model}' is not a model name. Kept {current}."
    if not translator.is_stable(model):
        return f"{ICON_WARNING} {model} is a preview / experimental build - those change without notice. Kept {current}."
    if model == current:
        return f"Already using {current}."
    try:
        await translator.check_model(model)
    except TranslatorError as e:
        return f"{ICON_WARNING} {model} did not work ({e}). Kept {current}."
    translator.set_model(model, by_user_id)
    return f"✅ The join form now translates with {model} (was {current})."



def _keyboard(models: list, current: str) -> InlineKeyboardMarkup:
    rows = []
    for m in models[:MAX_BUTTONS]:
        data = f"{CALLBACK_PREFIX}set_{m['id']}"
        if len(data.encode()) <= 64:                      # Telegram's limit for callback data
            rows.append([InlineKeyboardButton(("✅ " if m["id"] == current else "") + m["id"], callback_data=data)])
    rows.append([InlineKeyboardButton(f"Keep {current}", callback_data=KEEP)])
    return InlineKeyboardMarkup(rows)


async def geminimodel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner-only, DM-only (Type 3). See the module docstring."""
    if not await require_owner(update, OWNER_USER_IDS):
        return
    if not await require_dm_only(update, "geminimodel"):
        return
    reply = update.message.reply_text
    if context.args:
        await reply(await switch_model(context.args[0].strip(), update.effective_user.id))
        return
    if not translator.is_configured():
        await reply(_current_text())
        return
    try:
        models = await translator.list_models()
    except TranslatorError as e:
        await reply(f"{_current_text()}\n\n{ICON_WARNING} I could not get the list of models: {e}")
        return
    current = translator.get_model()
    names = {m["id"] for m in models}
    note = "" if current in names else f"\n{ICON_WARNING} The current model is not in the list any more - pick another one."
    more = f"\n(showing the first {MAX_BUTTONS} of {len(models)})" if len(models) > MAX_BUTTONS else ""
    await reply(f"{_current_text()}{note}\n\nFree-tier models available now (newest Flash / Flash-Lite, no preview) - tap one to switch, or keep the current one:{more}",
                reply_markup=_keyboard(models, current))


async def geminimodel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A tap in the /geminimodel list (gm_set_<model> or gm_keep). Owners only, in a DM only."""
    query = update.callback_query
    if query.from_user.id not in OWNER_USER_IDS or query.message is None or query.message.chat.type != "private":
        await query.answer()
        return
    await query.answer()
    if query.data == KEEP:
        text = f"Kept {translator.get_model()}."
    else:
        text = await switch_model((query.data or "")[len(CALLBACK_PREFIX + "set_"):], query.from_user.id)
    try:
        await query.edit_message_text(f"{text}\n\n{_current_text()}")
    except Exception:
        await query.message.reply_text(text)
