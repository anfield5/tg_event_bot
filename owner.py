"""
Owner-only commands: /version, /lockbot, /showtable, /setsub, /allchats (and its pagination buttons), /updatefeature.
Moved out of subscription.py in 4.14; subscription.py keeps the tier checks, /setsheet and /plan.
"""
import platform
import time
from datetime import datetime, timedelta

import telegram
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

import subscription
from config import ICON_WARNING, CONTROL_SHEET_ID, BOT_VERSION, STARTED_AT, logger
from utils import escape_markdown, require_dm_only, require_owner, format_uptime
from db import get_connection, get_all_features, update_feature_flag, _NO_CHANGE as _LIMIT_NO_CHANGE, set_bot_locked
from sheets import sync_control_sheet_botconfig, open_spreadsheet, get_service_account_email
from subscription import SUBS_DATE_FORMAT


async def version_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only and DM-only (Type 3, like /lockbot). Shows which build is
    actually RUNNING: the version, when the process started (so "did my
    deploy really restart it?" has an answer) and the Python /
    python-telegram-bot versions it runs on. Non-owners get silence, so the
    command's existence isn't revealed.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return
    if not await require_dm_only(update, "version"):
        return

    started = datetime.fromtimestamp(STARTED_AT).astimezone().strftime("%d.%m.%Y %H:%M:%S %Z")
    uptime = format_uptime(time.time() - STARTED_AT)
    text = (
        "🤖 *Bot version*\n"
        f"Version: `{escape_markdown(BOT_VERSION)}`\n"
        f"Started: {escape_markdown(started)} \\(up {escape_markdown(uptime)}\\)\n"
        f"Python: `{escape_markdown(platform.python_version())}`\n"
        f"python\\-telegram\\-bot: `{escape_markdown(telegram.__version__)}`"
    )
    await update.message.reply_text(text, parse_mode="MarkdownV2")


async def lockbot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only. /lockbot on makes the bot ignore every command and
    button click from anyone NOT in OWNER_USER_IDS, across every chat -
    a global emergency switch, not scoped to any one group. /lockbot off
    restores normal FREE-tier availability for everyone.

    The actual enforcement lives in main.py's own early-group gate
    handler (checked before any other handler runs, via
    ApplicationHandlerStop) - this command only flips the persisted
    flag that gate reads.

    Gated the same way /setsub is: OWNER_USER_IDS, not chat admin
    status - an anonymous poster gets a specific message asking them to
    de-anonymize (their identity can't be verified either way), anyone
    else who isn't an owner gets silence, so the command's existence
    isn't revealed to non-owners.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "lockbot"):
        return

    args = context.args
    if not args or args[0].strip().lower() not in ("on", "off"):
        await update.message.reply_text(
            "❌ *Syntax:* `/lockbot on` or `/lockbot off`",
            parse_mode="MarkdownV2",
        )
        return

    mode = args[0].strip().lower()
    set_bot_locked(mode == "on")

    if mode == "on":
        await update.message.reply_text(
            "🔒 Bot is now locked \\- only owners can use any command or button until `/lockbot off`\\.",
            parse_mode="MarkdownV2",
        )
    else:
        await update.message.reply_text(
            "🔓 Bot is unlocked \\- back to normal availability for everyone\\.",
            parse_mode="MarkdownV2",
        )


async def showtable(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only diagnostic: /showtable <table_name> <sheet_name> runs
    SELECT * FROM <table_name> against the bot's own SQLite database
    and writes the results into the <sheet_name> tab of the Control
    Sheet (EventBot_Config), overwriting whatever was there before.

    table_name is checked against sqlite_master's real table list
    before it's ever interpolated into a raw SQL string - table/column
    names can't be passed as `?` placeholder parameters in SQLite, so
    this whitelist check IS the actual safety boundary here, not
    optional hardening on top of parameterization.

    sheet_name must already exist as a tab in EventBot_Config - this
    command only writes into an existing tab, it never creates one -
    an unknown sheet_name gets an explicit warning rather than silently
    doing nothing or crashing.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "showtable"):
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "❌ *Syntax:* `/showtable <table_name> <sheet_name>`",
            parse_mode="MarkdownV2",
        )
        return

    table_name, sheet_name = args[0], args[1]

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        valid_tables = {r[0] for r in cursor.fetchall()}
        if table_name not in valid_tables:
            await update.message.reply_text(
                f"❌ No such table: `{escape_markdown(table_name)}`\\.",
                parse_mode="MarkdownV2",
            )
            return

        cursor.execute(f"SELECT * FROM {table_name}")  # safe - table_name verified against sqlite_master above
        rows = cursor.fetchall()
        headers = [desc[0] for desc in cursor.description]

    if not CONTROL_SHEET_ID:
        await update.message.reply_text(
            "❌ `CONTROL_SHEET_ID` is not configured\\.", parse_mode="MarkdownV2"
        )
        return

    try:
        ss = await open_spreadsheet(CONTROL_SHEET_ID)
        existing_titles = {ws.title for ws in await ss.worksheets()}
        if sheet_name not in existing_titles:
            await update.message.reply_text(
                f"⚠️ No tab named `{escape_markdown(sheet_name)}` found in EventBot\\_Config\\.",
                parse_mode="MarkdownV2",
            )
            return

        ws = await ss.worksheet(sheet_name)
        grid = [headers] + [[str(v) if v is not None else "" for v in row] for row in rows]

        try:
            existing_row_count = len(await ws.get_all_values())
        except Exception:
            existing_row_count = 0

        await ws.update("A1", grid)
        if existing_row_count > len(grid):
            await ws.batch_clear([f"A{len(grid) + 1}:Z{existing_row_count}"])

        await update.message.reply_text(
            f"✅ `{escape_markdown(table_name)}` \\({len(rows)} rows\\) written to `{escape_markdown(sheet_name)}`\\.",
            parse_mode="MarkdownV2",
        )
    except Exception as e:
        logger.error(f"showtable failed: {e}")
        await update.message.reply_text(
            "❌ Failed to write to the sheet \\- check logs\\.", parse_mode="MarkdownV2"
        )


async def setsub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only. The simplest possible manual subscription control - no
    payment automation at all, since payment is confirmed by hand (crypto,
    checked by the bot owner) anyway:

      /setsub <chat_id> on <days>   - activate/extend premium by <days>
      /setsub <chat_id> off         - deactivate premium immediately

    Deliberately gated on the bot owner(s)' own Telegram user_id
    (subscription.OWNER_USER_IDS), NOT on "is admin in this chat" - a hub's own admin
    could otherwise just grant themselves a free subscription.

    After every change, pushes the updated all_groups to the Control
    Sheet's "MAIN" tab, so you can see every group's status there without
    needing to run any command.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "setsub"):
        return

    args = context.args
    if len(args) < 2:
        await update.message.reply_text(
            "❌ *Syntax:* `/setsub <chat_id> on <days>` or `/setsub <chat_id> off`",
            parse_mode="MarkdownV2",
        )
        return

    target_chat_id = args[0]
    mode           = args[1].lower()

    # Best-effort: snapshot the group's display name for the Control Sheet,
    # so it shows something more useful than a bare numeric chat_id. Not
    # fatal if this fails (e.g. bot isn't in that chat) - falls back to None.
    chat_name = None
    is_channel_target = False
    try:
        chat_obj  = await context.bot.get_chat(int(target_chat_id))
        chat_name = chat_obj.title or chat_obj.username
        is_channel_target = chat_obj.type == "channel"
    except Exception as e:
        logger.error(f"setsub: could not fetch chat name for {target_chat_id}: {e}")

    if is_channel_target:
        await update.message.reply_text(
            f"❌ `{escape_markdown(target_chat_id)}` is a channel, not a group\\. Channels don't have an "
            f"independent subscription in this system \\(same as child groups\\) \\- only hubs \\(groups\\) "
            f"can be granted PRO via /setsub\\. This wasn't written anywhere\\.",
            parse_mode="MarkdownV2",
        )
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT type, subs_date_end FROM all_groups WHERE chat_id = ?",
            (target_chat_id,),
        )
        existing = cursor.fetchone()

        if mode == "off":
            if existing:
                cursor.execute(
                    "UPDATE all_groups SET type = 'FREE', chat_name = COALESCE(?, chat_name) WHERE chat_id = ?",
                    (chat_name, target_chat_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO all_groups (chat_id, chat_name, type) VALUES (?, ?, 'FREE')",
                    (target_chat_id, chat_name),
                )
            conn.commit()
            await update.message.reply_text(
                f"✅ Subscription turned *off* for `{target_chat_id}`\\.",
                parse_mode="MarkdownV2",
            )
            await subscription._push_control_sheet_main()
            return

        if mode == "on":
            if len(args) < 3 or not args[2].isdigit():
                await update.message.reply_text(
                    "❌ *Syntax:* `/setsub <chat_id> on <days>`", parse_mode="MarkdownV2"
                )
                return
            days = int(args[2])

            # Extending an still-active subscription adds to its CURRENT end
            # date, not to "now" - otherwise renewing a few days early would
            # throw away the remaining days instead of stacking on top.
            base = datetime.now()
            if existing and existing[0] == "PRO" and existing[1]:
                try:
                    prior_end = datetime.strptime(existing[1], SUBS_DATE_FORMAT)
                    if prior_end > base:
                        base = prior_end
                except ValueError:
                    pass

            new_end = (base + timedelta(days=days)).strftime(SUBS_DATE_FORMAT)
            new_start = existing[1] if existing and existing[0] == "PRO" and existing[1] else datetime.now().strftime(SUBS_DATE_FORMAT)

            if existing:
                cursor.execute(
                    "UPDATE all_groups SET type = 'PRO', subs_date_start = ?, subs_date_end = ?, chat_name = COALESCE(?, chat_name) WHERE chat_id = ?",
                    (new_start, new_end, chat_name, target_chat_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO all_groups (chat_id, chat_name, type, subs_date_start, subs_date_end) VALUES (?, ?, 'PRO', ?, ?)",
                    (target_chat_id, chat_name, new_start, new_end),
                )
            conn.commit()
            reminder = ""
            sa_email = get_service_account_email()
            if sa_email:
                reminder = (
                    f"\n\n💡 To let this group use /setsheet, have them share their Google Sheet "
                    f"with `{escape_markdown(sa_email)}` \\(Editor access\\)\\."
                )
            await update.message.reply_text(
                f"✅ Subscription *on* for `{target_chat_id}` until `{new_end}`\\.{reminder}",
                parse_mode="MarkdownV2",
            )
            await subscription._push_control_sheet_main()
            return

    await update.message.reply_text(
        "❌ *Syntax:* `/setsub <chat_id> on <days>` or `/setsub <chat_id> off`",
        parse_mode="MarkdownV2",
    )


# ---------------------------------------------------------------------------
# Owner-only: browse every group/channel the bot is in
# ---------------------------------------------------------------------------

_PAGE_SIZE = 10


def _paginate_groups_text(rows, page: int):
    """
    rows: list of (chat_id, chat_name, type, visibility, sheet_name,
    owner_group_id) tuples, already filtered/sorted by the caller. Returns
    (text, has_prev, has_next) for the given 0-indexed page.
    """
    start = page * _PAGE_SIZE
    page_rows = rows[start:start + _PAGE_SIZE]

    blocks = []
    for chat_id, chat_name, chat_type, visibility, sheet_name, owner_group_id in page_rows:
        vis_line = "visible" if visibility == "public" else "hidden"
        owner_line = escape_markdown(owner_group_id) if owner_group_id else "none"
        sheet_line = escape_markdown(sheet_name) if sheet_name else "none"
        blocks.append(
            f"id\\_group: {escape_markdown(chat_id)}\n"
            f"group name: {escape_markdown(chat_name or 'unknown')}\n"
            f"subscription\\_status: {chat_type}\n"
            f"visibility: {vis_line}\n"
            f"owner\\_group\\_id: {owner_line}\n"
            f"sheetname: {sheet_line}"
        )
    text = "\n\n".join(blocks) if blocks else "No groups found\\."

    has_prev = page > 0
    has_next = start + _PAGE_SIZE < len(rows)
    return text, has_prev, has_next


def _paginate_channels_text(rows, page: int):
    """rows: list of (chat_id, chat_name, visibility, owner_group_id) tuples."""
    start = page * _PAGE_SIZE
    page_rows = rows[start:start + _PAGE_SIZE]

    blocks = []
    for chat_id, chat_name, visibility, owner_group_id in page_rows:
        vis_line = "visible" if visibility == "public" else "hidden"
        owner_line = escape_markdown(owner_group_id) if owner_group_id else "none"
        blocks.append(
            f"id\\_channel: {escape_markdown(chat_id)}\n"
            f"channel name: {escape_markdown(chat_name or 'unknown')}\n"
            f"visibility: {vis_line}\n"
            f"owner\\_group\\_id: {owner_line}"
        )
    text = "\n\n".join(blocks) if blocks else "No channels found\\."

    has_prev = page > 0
    has_next = start + _PAGE_SIZE < len(rows)
    return text, has_prev, has_next


def _pagination_keyboard(has_prev: bool, has_next: bool, callback_prefix: str, page: int):
    if not has_prev and not has_next:
        return None
    row = []
    if has_prev:
        row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"{callback_prefix}_{page - 1}"))
    if has_next:
        row.append(InlineKeyboardButton("Next ▶️", callback_data=f"{callback_prefix}_{page + 1}"))
    return InlineKeyboardMarkup([row])


async def allgroups_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only. Lists every group the bot is currently in (all_groups),
    10 at a time with Prev/Next buttons. /allchats -pro shows only PRO
    groups.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "allchats"):
        return

    pro_only = bool(context.args) and context.args[0].strip().lower() in ("-pro", "--pro")

    with get_connection() as conn:
        cursor = conn.cursor()
        if pro_only:
            cursor.execute(
                "SELECT g.chat_id, g.chat_name, g.type, g.visibility, g.sheet_name, "
                "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = g.chat_id LIMIT 1) "
                "FROM all_groups g WHERE g.type = 'PRO' ORDER BY g.chat_id"
            )
        else:
            cursor.execute(
                "SELECT g.chat_id, g.chat_name, g.type, g.visibility, g.sheet_name, "
                "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = g.chat_id LIMIT 1) "
                "FROM all_groups g ORDER BY g.chat_id"
            )
        rows = cursor.fetchall()

    prefix = "allgroupspro" if pro_only else "allgroups"
    text, has_prev, has_next = _paginate_groups_text(rows, 0)
    keyboard = _pagination_keyboard(has_prev, has_next, prefix, 0)
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=keyboard)


async def allgroups_page_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the Prev/Next buttons under /allchats (and /allchats -pro)."""
    query = update.callback_query
    await query.answer()

    if update.effective_user.id not in subscription.OWNER_USER_IDS:
        return

    prefix, page_str = query.data.rsplit("_", 1)
    page = int(page_str)
    pro_only = prefix == "allgroupspro"

    with get_connection() as conn:
        cursor = conn.cursor()
        if pro_only:
            cursor.execute(
                "SELECT g.chat_id, g.chat_name, g.type, g.visibility, g.sheet_name, "
                "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = g.chat_id LIMIT 1) "
                "FROM all_groups g WHERE g.type = 'PRO' ORDER BY g.chat_id"
            )
        else:
            cursor.execute(
                "SELECT g.chat_id, g.chat_name, g.type, g.visibility, g.sheet_name, "
                "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = g.chat_id LIMIT 1) "
                "FROM all_groups g ORDER BY g.chat_id"
            )
        rows = cursor.fetchall()

    text, has_prev, has_next = _paginate_groups_text(rows, page)
    keyboard = _pagination_keyboard(has_prev, has_next, prefix, page)
    await query.edit_message_text(text, parse_mode="MarkdownV2", reply_markup=keyboard)


async def allchannels_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner-only. Lists every channel the bot is currently in (all_channels), 10 at a time."""
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "allchannels"):
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT c.chat_id, c.chat_name, c.visibility, "
            "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = c.chat_id LIMIT 1) "
            "FROM all_channels c ORDER BY c.chat_id"
        )
        rows = cursor.fetchall()

    text, has_prev, has_next = _paginate_channels_text(rows, 0)
    keyboard = _pagination_keyboard(has_prev, has_next, "allchannels", 0)
    await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=keyboard)


async def allchannels_page_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles the Prev/Next buttons under /allchats -c."""
    query = update.callback_query
    await query.answer()

    if update.effective_user.id not in subscription.OWNER_USER_IDS:
        return

    page = int(query.data.rsplit("_", 1)[1])

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT c.chat_id, c.chat_name, c.visibility, "
            "(SELECT owner_chat_id FROM sub_chats WHERE chat_id = c.chat_id LIMIT 1) "
            "FROM all_channels c ORDER BY c.chat_id"
        )
        rows = cursor.fetchall()

    text, has_prev, has_next = _paginate_channels_text(rows, page)
    keyboard = _pagination_keyboard(has_prev, has_next, "allchannels", page)
    await query.edit_message_text(text, parse_mode="MarkdownV2", reply_markup=keyboard)


async def allchats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only, DM-only. One command to browse every chat the bot is in (replaces /allgroups and /allchannels):
    /allchats        - groups, 10 per page
    /allchats -pro   - only PRO groups
    /allchats -c     - channels
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return
    if not await require_dm_only(update, "allchats"):
        return

    given = [a.strip().lower() for a in (context.args or [])]
    if any(a in ("-c", "-channels", "--channels") for a in given):
        await allchannels_command(update, context)
        return
    unknown = [a for a in given if a not in ("-g", "-groups", "--groups", "-pro", "--pro")]
    if unknown:
        await update.message.reply_text(
            f"{ICON_WARNING} Unknown option {escape_markdown(unknown[0])}\\. Use `/allchats` \\(groups\\), "
            f"`/allchats \\-pro` \\(PRO groups\\) or `/allchats \\-c` \\(channels\\)\\.",
            parse_mode="MarkdownV2",
        )
        return
    await allgroups_command(update, context)


async def _push_control_sheet_botconfig() -> bool:
    """Reads all of all_features and pushes it to the Control Sheet's 'BOTCONFIG' tab."""
    rows = get_all_features()
    return await sync_control_sheet_botconfig(rows)


async def set_feature_flag(feature_key: str, min_tier: str, limit_count=_LIMIT_NO_CHANGE) -> bool:
    """
    THE way to change what tier a feature requires (and optionally its
    limit_count) - writes to all_features (db.update_feature_flag) and
    then immediately re-syncs the Control Sheet's BOTCONFIG tab, so it can
    never drift out of date with the table. Powers /updatefeature.

    min_tier must be one of "FREE", "PRO", "OWNER". limit_count: omit to
    leave the current value untouched, pass None to clear it (unlimited),
    or an int to set/change it. limit_count only ever applies while a chat
    is AT min_tier exactly - any tier above is unlimited by construction.
    """
    update_feature_flag(feature_key, min_tier, limit_count=limit_count)
    return await _push_control_sheet_botconfig()


async def updatefeature(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Owner-only. Changes which tier a feature requires and/or its usage
    limit - the live command powering set_feature_flag().

    Usage: /updatefeature <feature_key> [-minlevel free|pro|owner] [-limit N]
      /updatefeature shareevent -minlevel pro            - PRO-gated; limit resets to unlimited (tier changed, -limit omitted)
      /updatefeature shareevent -limit 10                 - limit set to 10, tier untouched
      /updatefeature shareevent -minlevel free -limit 5   - both changed explicitly, in one call
      /updatefeature shareevent -limit 0                  - limit cleared (unlimited), tier untouched

    At least one of -minlevel/-limit is required, or nothing changes (and
    the command says so instead of silently doing nothing).

    Default handling when -limit is omitted:
    - -minlevel also omitted, or given but matches the CURRENT tier ->
      the existing limit is kept exactly as it was
    - -minlevel actually changes the tier -> the limit resets to
      unlimited (a cap set for the old tier may not make sense for the
      new one) - called out explicitly in the reply, never silent

    limit_count only ever applies while a chat's own tier is AT min_tier
    exactly - any tier above is unlimited by construction, so there is no
    way to misconfigure an "inversion" (a higher tier ending up more
    restricted than a lower one) anymore.

    Same subscription.OWNER_USER_IDS gating as /setsub, not chat admin status.
    """
    if not await require_owner(update, subscription.OWNER_USER_IDS):
        return

    if not await require_dm_only(update, "updatefeature"):
        return

    args = context.args
    if len(args) < 1:
        await update.message.reply_text(
            "❌ *Syntax:* `/updatefeature <feature_key> [-minlevel free|pro|owner] [-limit N]`\n"
            "At least one of `\\-minlevel`/`\\-limit` is required\\. `\\-limit 0` clears the limit \\(unlimited\\)\\.",
            parse_mode="MarkdownV2",
        )
        return

    feature_key = args[0]
    existing = get_all_features()
    if feature_key not in {row[0] for row in existing}:
        await update.message.reply_text(
            f"🔍 Unknown feature\\_key `{escape_markdown(feature_key)}`\\. "
            f"Check `BOTCONFIG` in the Control Sheet for valid keys\\.",
            parse_mode="MarkdownV2",
        )
        return
    current_row = next(r for r in existing if r[0] == feature_key)
    current_min_tier, current_limit = current_row[2], current_row[3]

    level_map = {"free": "FREE", "pro": "PRO", "owner": "OWNER"}
    new_min_tier = None
    if "-minlevel" in args:
        idx = args.index("-minlevel")
        if idx + 1 >= len(args) or args[idx + 1].strip().lower() not in level_map:
            await update.message.reply_text(
                "❌ `\\-minlevel` must be followed by one of `free`, `pro`, `owner`\\.",
                parse_mode="MarkdownV2",
            )
            return
        new_min_tier = level_map[args[idx + 1].strip().lower()]

    limit_given = False
    new_limit = None
    if "-limit" in args:
        idx = args.index("-limit")
        if idx + 1 >= len(args) or not args[idx + 1].lstrip("-").isdigit():
            await update.message.reply_text(
                "❌ `\\-limit` must be followed by a number \\(`0` clears it \\- unlimited\\)\\.",
                parse_mode="MarkdownV2",
            )
            return
        n = int(args[idx + 1])
        limit_given = True
        new_limit = None if n == 0 else n

    if new_min_tier is None and not limit_given:
        await update.message.reply_text(
            f"{ICON_WARNING} No changes given \\- specify `\\-minlevel` and/or `\\-limit`\\. "
            f"`{escape_markdown(feature_key)}` was left unchanged\\.",
            parse_mode="MarkdownV2",
        )
        return

    final_min_tier = new_min_tier if new_min_tier is not None else current_min_tier
    tier_changed = new_min_tier is not None and new_min_tier != current_min_tier
    limit_reset_note = ""

    if limit_given:
        ok = await set_feature_flag(feature_key, final_min_tier, limit_count=new_limit)
        final_limit = new_limit
    elif tier_changed:
        ok = await set_feature_flag(feature_key, final_min_tier, limit_count=None)
        final_limit = None
        limit_reset_note = "\n\nLimit was reset to unlimited since the tier changed\\."
    else:
        ok = await set_feature_flag(feature_key, final_min_tier)  # limit left untouched (sentinel)
        final_limit = current_limit

    status_icon = "✅" if ok else ICON_WARNING
    sync_note = "" if ok else " \\(BOTCONFIG sync failed \\- check CONTROL\\_SHEET\\_ID/permissions\\)"
    limit_display = "none" if final_limit is None else str(final_limit)
    await update.message.reply_text(
        f"{status_icon} `{escape_markdown(feature_key)}` set to *{final_min_tier}*, "
        f"limit: {limit_display}{sync_note}\\.{limit_reset_note}",
        parse_mode="MarkdownV2",
    )
