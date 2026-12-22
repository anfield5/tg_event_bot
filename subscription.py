"""
Subscription tiers (free/premium), owner-controlled manual activation, and
the Control Sheet sync that mirrors all_groups for visibility.

Payment itself is confirmed by hand (crypto, checked by the bot owner) -
there is deliberately no payment automation here.
"""

import re
import sqlite3
from datetime import datetime

from telegram import Update
from telegram.ext import ContextTypes

from config import ICON_WARNING, ICON_STATS, OWNER_USER_IDS, logger
from utils import escape_markdown, is_real_admin, require_dm_only, require_owner
from db import get_connection
from hub_resolver import resolve_hub_chat_id, register_hub_command
from sheets import sync_control_sheet_main, sync_control_sheet_channels, sync_control_sheet_chats_log, open_spreadsheet, get_service_account_email

SUBS_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"  # ISO-ish, chosen so string comparison
# isn't relied upon anywhere - always parsed via strptime, but kept
# unambiguous/sortable as a matter of hygiene for anyone reading the DB directly.


def is_premium(chat_id: str) -> bool:
    """
    True if this hub currently has an active premium subscription.
    Auto-expires: type='PRO' with a subs_date_end in the past is treated
    as NOT premium, without needing any background job to flip the flag back -
    the flag only ever matters at the moment a premium-gated command runs.
    """
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT type, subs_date_end FROM all_groups WHERE chat_id = ?",
            (str(chat_id),),
        )
        row = cursor.fetchone()

    if not row or row[0] != "PRO" or not row[1]:
        return False
    try:
        return datetime.strptime(row[1], SUBS_DATE_FORMAT) > datetime.now()
    except ValueError:
        return False


def has_feature(chat_id: str, feature_key: str) -> bool:
    """
    General availability check against all_features, for anything beyond
    the plain PRO/FREE split that is_premium() covers - e.g. "verification"
    or "add_extra_member", which are independently configurable via
    set_feature_flag() even though they default to FREE.

    Only meaningful for FREE/PRO-tier features. A group's own subscription
    is never "OWNER" (that tier is gated on OWNER_USER_IDS, the caller's own
    identity - unrelated to any group's subscription), so checking an
    OWNER-tier feature_key here will always return False; that's correct,
    not a bug - use the OWNER_USER_IDS check directly for those instead.

    Unknown feature_key (typo, or not seeded) defaults to False rather than
    silently allowing everything - fail closed, not open.
    """
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT min_tier FROM all_features WHERE feature_key = ?", (feature_key,))
        row = cursor.fetchone()

    if not row:
        return False

    tier_order = {"FREE": 0, "PRO": 1, "OWNER": 2}
    group_tier = "PRO" if is_premium(chat_id) else "FREE"
    return tier_order.get(group_tier, -1) >= tier_order.get(row[0], 99)


def feature_min_tier(feature_key: str):
    """The feature's current min_tier ("FREE" / "PRO" / "OWNER"), or None if it isn't seeded."""
    with get_connection() as conn:
        row = conn.execute("SELECT min_tier FROM all_features WHERE feature_key = ?", (feature_key,)).fetchone()
    return row[0] if row else None


def feature_available(chat_id: str, user_id: int, feature_key: str) -> bool:
    """
    Tier-aware availability that - unlike has_feature() - also understands the
    OWNER tier, which is gated on WHO is asking (OWNER_USER_IDS), not on the
    hub's subscription. Honours whatever min_tier the owner currently has set
    with /updatefeature, so opening a feature up later (e.g. -minlevel pro)
    needs no code change. Unknown feature -> False (fail closed).
    """
    tier = feature_min_tier(feature_key)
    if tier is None:
        return False
    if tier == "OWNER":
        return user_id in OWNER_USER_IDS
    return has_feature(chat_id, feature_key)


async def require_feature(update: Update, feature_key: str, feature_label: str, chat_id: str = None) -> bool:
    """
    Gate for a command backed by an all_features row; True = caller may
    proceed. Otherwise the denial is handled the way that tier already is
    everywhere else, and False is returned:
      OWNER - owners only; total silence for everyone else (require_owner),
              so a not-yet-released command isn't advertised
      PRO   - the usual "PRO-only feature" upgrade message (require_premium)
      FREE  - always allowed
    Unknown feature -> silent False.
    """
    tier = feature_min_tier(feature_key)
    if tier is None:
        return False
    if tier == "OWNER":
        return await require_owner(update, OWNER_USER_IDS)
    if tier == "PRO":
        return await require_premium(update, feature_label, chat_id)
    return True


# all_features (db.get_all_features) is now the single source of truth
# for what's available at each tier - see set_feature_flag() below and
# _push_control_sheet_botconfig(), which mirrors it to the Control Sheet's
# "BOTCONFIG" tab every time it's called.


async def require_premium(update: Update, feature_label: str, chat_id: str = None) -> bool:
    """
    Call at the top of a premium-only command. Returns True if the
    invoking chat's hub is premium (caller proceeds normally); otherwise
    sends the upgrade message and returns False (caller should just return).

    `chat_id` can be passed explicitly when the caller has already resolved
    the real hub to act on (e.g. via hub_resolver.resolve_hub_chat_id for a
    command run from a DM) - otherwise it defaults to
    update.effective_chat.id, which is only correct when the command was
    run directly inside the group itself.
    """
    if chat_id is None:
        chat_id = str(update.effective_chat.id)
    if is_premium(chat_id):
        return True
    # A callback-query-triggered Update has update.message = None in PTB -
    # the message to reply against is update.callback_query.message instead.
    reply_target = update.message or (update.callback_query.message if update.callback_query else None)
    if reply_target is None:
        return False
    await reply_target.reply_text(
        f"{ICON_WARNING} *{escape_markdown(feature_label)}* is a PRO\\-only feature\\. "
        f"Use /setsub info or contact the bot owner to upgrade\\.",
        parse_mode="MarkdownV2",
    )
    return False


async def _push_control_sheet_main() -> bool:
    """Reads all of all_groups and pushes it to the Control Sheet's 'GROUPS' tab."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT chat_id, chat_name, type, sheet_id, sheet_name, subs_date_start, subs_date_end, "
            "visibility, date_bot_add, role FROM all_groups"
        )
        rows = cursor.fetchall()
    return await sync_control_sheet_main(rows)


async def _push_control_sheet_channels() -> bool:
    """Reads all of all_channels and pushes it to the Control Sheet's 'CHANNELS' tab."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id, chat_name, visibility, date_bot_add, role FROM all_channels")
        rows = cursor.fetchall()
    return await sync_control_sheet_channels(rows)


async def _push_control_sheet_chats_log() -> bool:
    """
    Reads all of all_chats_bot_log (the historical add/remove trail - see
    register_chat_removed) and pushes it to the Control Sheet's
    'chats_log' tab.
    """
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT chat_id, date_bot_add, date_bot_remove FROM all_chats_bot_log")
        rows = cursor.fetchall()
    return await sync_control_sheet_chats_log(rows)


@register_hub_command("setsheet")
async def setsheet(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Binds this hub group to its own Google Sheet, by spreadsheet ID or full
    URL (the ID is extracted automatically from a pasted URL). Requires:
      1. This hub to be premium (free tier never writes to Sheets at all).
      2. The caller to be an admin of this chat.

    The sheet must already be shared with the bot's service account
    (GOOGLE_CREDENTIALS_JSON's client_email) with Editor access - this is
    verified immediately by actually opening it and reading its title,
    rather than trusting the ID blindly.
    """
    if not await require_dm_only(update, "setsheet"):
        return

    chat_id = await resolve_hub_chat_id(update, context, "setsheet", override_chat_id)
    if chat_id is None:
        return

    if not await require_premium(update, "Google Sheets binding (/setsheet)", chat_id=chat_id):
        return

    admin_ok = await is_real_admin(
        context.bot, chat_id, update.effective_user, message=update.message
    )
    if not admin_ok:
        await update.message.reply_text("⛔️ Only admins can use /setsheet\\.", parse_mode="MarkdownV2")
        return

    args = context.args
    if not args:
        await update.message.reply_text(
            "❌ *Syntax:* `/setsheet <sheetid|sheeturl>`", parse_mode="MarkdownV2"
        )
        return

    raw = args[0]
    m = re.search(r"/d/([a-zA-Z0-9-_]+)", raw)
    sheet_id = m.group(1) if m else raw

    try:
        ss = await open_spreadsheet(sheet_id)
        if not ss:
            raise ValueError("open_spreadsheet returned nothing")
        sheet_name = ss.title
    except Exception as e:
        logger.error(f"setsheet: could not open sheet {sheet_id}: {e}")
        await update.message.reply_text(
            "❌ Could not open that spreadsheet\\. Make sure the ID/URL is correct and the sheet is "
            "shared with the bot's service account \\(Editor access\\)\\.",
            parse_mode="MarkdownV2",
        )
        return

    # Opening/reading the title above only confirms VIEW access - a
    # Viewer-only share would ALSO succeed there, then fail on the first
    # real write later (e.g. appending to Events). Round-trip A1 on the
    # first worksheet to actually test Editor access: read it, write the
    # SAME value back. Safe even if something goes wrong mid-way (worst
    # case A1 gets re-written with its own original value).
    edit_access_confirmed = True
    try:
        first_ws = await ss.sheet1
        current_a1 = await first_ws.acell("A1")
        await first_ws.update_acell("A1", current_a1.value or "")
    except Exception as e:
        logger.error(f"setsheet: edit-access probe failed for {sheet_id}: {e}")
        edit_access_confirmed = False

    with get_connection() as conn:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE all_groups SET sheet_id = ?, sheet_name = ? WHERE chat_id = ?",
                (sheet_id, sheet_name, chat_id),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            await update.message.reply_text(
                "❌ That spreadsheet is already bound to a different group\\.",
                parse_mode="MarkdownV2",
            )
            return

    warning = ""
    if not edit_access_confirmed:
        sa_email = get_service_account_email()
        email_note = f" \\(`{escape_markdown(sa_email)}`\\)" if sa_email else ""
        warning = (
            f"\n\n{ICON_WARNING} Could only confirm *view* access, not *edit* \\- writes to this sheet "
            f"will likely fail\\. Make sure the bot's service account{email_note} has *Editor* access, "
            f"not just Viewer\\."
        )

    await update.message.reply_text(
        f"✅ This group is now bound to `{sheet_name}`\\.{warning}",
        parse_mode="MarkdownV2",
    )
    await _push_control_sheet_main()


@register_hub_command("plan")
async def plan_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Shows this hub's current subscription tier, when it expires (if PRO),
    and which Google Sheet it's bound to (if any). Read-only - just a quick
    way to check settings without hunting through other commands or the
    Control Sheet (which only the bot owner can see).
    """
    chat_id = await resolve_hub_chat_id(update, context, "plan", override_chat_id)
    if chat_id is None:
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT type, subs_date_end, sheet_id, sheet_name, chat_name FROM all_groups WHERE chat_id = ?",
            (chat_id,),
        )
        row = cursor.fetchone()

    pro = is_premium(chat_id)
    type_line = "PRO" if pro else "FREE"

    if pro:
        due_date = row[1] if row and row[1] else "unknown"
        due_line = escape_markdown(due_date)
    else:
        due_line = "unlimited"

    # Only shown in DM - the "sticky selected group" a DM command targets
    # can silently differ from whichever group the person is thinking of,
    # with nothing else in this reply to reveal that. Redundant (and
    # skipped) when the command is run directly inside the group itself,
    # since the person is obviously already looking right at it.
    is_dm = update.effective_chat.type == "private"
    group_name = (row[4] if row and row[4] else chat_id) if is_dm else None
    header = f"{ICON_STATS} *Plan for {escape_markdown(group_name)}*" if group_name else f"{ICON_STATS} *Plan*"

    lines = [
        header,
        "",
        f"Type: {type_line}",
        f"Due Date: {due_line}",
    ]
    if pro:
        sheet_line = escape_markdown(row[3]) if row and row[2] and row[3] else "not bound \\- see /setsheet"
        lines.append(f"Sheet: {sheet_line}")

    await update.message.reply_text("\n".join(lines), parse_mode="MarkdownV2")

