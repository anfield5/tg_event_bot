import json
import re
from uuid import uuid4

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.error import BadRequest

from keyboard import create_event_keyboard
from subscription import is_premium, has_feature, require_feature
# Re-exported on purpose: main.py (and many tests) take these names through `handlers`.
from aliases import alias_command, setalias, removealias, listalias  # noqa: F401
from monitors import monitor_command, addmonitor, removemonitor, listmonitors  # noqa: F401
from help_system import (  # noqa: F401
    userid, chatid, help_command, help_callback_handler, help_back_handler,
    upgrade_info_callback_handler,
)
from event_engine import update_all_shared_views, button_handler  # noqa: F401
from event_engine import refresh_reopen_buttons
from event_engine import get_event_lock, schedule_view_refresh, _mention_link, _render_waitlist_local, _render_waitlist_all, _promotion_announcement_text

from config import DEFAULT_GOING_ICON, DEFAULT_NOTGOING_ICON, logger, ICON_SHARED, ICON_STATS, ICON_WARNING, ICON_CLOCK, ICON_NOTIFY, ICON_ADMIN_ONLY
from utils import escape_markdown, now2ddmmyy, parse_event_date, is_real_admin, GROUP_ANONYMOUS_BOT_ID
from utils import has_extra_player_prompt, pop_extra_player_prompt
import richtext
import joinform
from db import is_hideability_active, headcount_from_rows, is_reopen_active, get_connection, get_feature_limit_for_chat, dedupe_waitlist
from hub_resolver import resolve_hub_chat_id, register_hub_command
from sheets import get_sheet_for_chat, open_spreadsheet, delete_event_from_sheet, mark_event_row_canceled


# events.event_status: -1 canceled / 0 open / 1 verification / 2 closed


# ---------------------------------------------------------------------------
# Argument parsers
# ---------------------------------------------------------------------------

async def _validate_limit_flag(message, chat_id: str, limit_raw: str):
    """
    Validates -limit's gate (event_limit feature) and value (must be a
    positive whole number). Shared by newevent and editevent, which had
    identical validation logic duplicated inline before this extraction.

    Returns the validated int on success. Returns None if a reply was
    already sent to the user (the caller should `return` immediately in
    that case, without proceeding any further).
    """
    if not has_feature(chat_id, "event_limit"):
        await message.reply_text(
            f"{ICON_WARNING} `\\-limit` requires a higher tier\\. Contact the bot owner to upgrade\\.",
            parse_mode="MarkdownV2",
        )
        return None
    if not limit_raw.isdigit() or int(limit_raw) <= 0:
        await message.reply_text(
            "❌ *Invalid `\\-limit` value\\.* Must be a whole number greater than 0\\.",
            parse_mode="MarkdownV2",
        )
        return None
    return int(limit_raw)


async def _validate_waitlist_visibility_flag(message, chat_id: str, waitlist_viz_raw: str):
    """
    Validates -wl/-waitlist's gate (same event_limit feature as -limit,
    since it's the same underlying waitlist mechanic - can now be set
    independently of -limit in the same command). Shared by newevent and
    editevent, which had identical validation logic duplicated inline
    before this extraction.

    Returns the raw value unchanged on success (already validated to be
    one of visible/hidden/onlycount by parse_event_args' own lookahead
    matching, so no further parsing needed here). Returns None if a
    reply was already sent to the user (the caller should `return`
    immediately in that case, without proceeding any further).
    """
    if not has_feature(chat_id, "event_limit"):
        await message.reply_text(
            f"{ICON_WARNING} `\\-wl`/`\\-waitlist` requires a higher tier\\. Contact the bot owner to upgrade\\.",
            parse_mode="MarkdownV2",
        )
        return None
    return waitlist_viz_raw


async def _validate_clickability_flag(message, chat_id: str, clickability_raw: str):
    """
    Validates -clc/-clickability's gate (the "clickability" feature).
    Shared by newevent and editevent, which had identical validation
    logic duplicated inline before this extraction (introduced when
    -clc was made a gated feature, item 3).

    Returns the raw value unchanged on success. Returns None if a reply
    was already sent to the user (the caller should `return` immediately
    in that case).
    """
    if not has_feature(chat_id, "clickability"):
        await message.reply_text(
            f"{ICON_WARNING} `\\-clc`/`\\-clickability` requires a higher tier\\. Contact the bot owner to upgrade\\.",
            parse_mode="MarkdownV2",
        )
        return None
    return clickability_raw


def parse_event_args(args: list):
    """
    Parses arguments for /newevent and /editevent.

    Supported flags
    ───────────────
    -gi / -goingicon <emoji>   – custom Going icon
    -ni / -notgoingicon <emoji>– custom Not-Going icon
    -d / -date <dd.mm.yyyy>     – event date (optionally followed by HH:MM)
        Examples:
            -date 14.07.2026
            -date 14.07.2026 19:00
    -limit <N> – caps going+guests across the whole event (main group +
        every share); once full, new Going clicks join the Waitlist
        instead. Gated behind the event_limit feature (PRO by default).
        Visibility of the Waitlist itself is now a SEPARATE flag, not a
        trailing word after the number:

    -wl / -waitlist visible|hidden|onlycount – controls Waitlist
        visibility in the POST itself:
          visible   – shown under Not Going. In the main hub's own post,
                      shows EVERY waiting person across every chat the
                      event was shared to (labeled "from <chat>" for
                      cross-chat entries); in a child chat's own post,
                      shows only that chat's own local entries.
          hidden    – nothing shown in any post (default); people still
                      queue normally, viewable only via /waitlist.
          onlycount – shows just the total count across every chat
                      combined, no names, in every post.
        /waitlist always returns everyone regardless of this setting -
        it's admin-only, not gated by the post's own visibility.
        Examples:
            -limit 20 -wl visible
            -limit 25 -waitlist onlycount
            -limit 30              (waitlist stays hidden by default)

    -ngl / -notgoinglist visible|hidden|onlycount – controls Not Going
        list visibility in the post, same visible/hidden/onlycount
        vocabulary as -waitlist:
          visible   – shown as before (default - matches every event's
                      behavior prior to this flag existing).
          hidden    – the Not Going section doesn't appear in the post
                      at all.
          onlycount – shows just the total count, no names.
        Examples:
            -ngl hidden
            -notgoinglist onlycount

    -clc / -clickability on|off – whether names in the post are
        clickable mentions (tg://user?id=...) or plain, non-linked text:
          on  (default) – every name in the post is a clickable mention.
          off – every name in the post is plain text, not clickable.
        Examples:
            -clc off
            -clickability on

    Returns: (event_name, going_icon, notgoing_icon, event_date_raw, total_limit_raw,
              waitlist_visibility_raw, notgoing_visibility_raw, clickability_raw)
    event_date_raw/total_limit_raw are the raw token(s); validation happens in the caller.
    waitlist_visibility_raw/notgoing_visibility_raw/clickability_raw are None if the flag wasn't given.
    """
    going_icon    = None
    notgoing_icon = None
    event_date    = None
    total_limit   = None
    waitlist_visibility_raw = None
    notgoing_visibility_raw = None
    clickability_raw = None

    gi_flags   = {"-gi", "-goingicon"}
    ni_flags   = {"-ni", "-notgoingicon"}
    date_flags = {"-d", "-date"}
    limit_flags = {"-limit"}
    waitlist_flags = {"-wl", "-waitlist"}
    notgoinglist_flags = {"-ngl", "-notgoinglist"}
    clickability_flags = {"-clc", "-clickability"}
    visibility_words = ("visible", "hidden", "onlycount")
    clickability_words = ("on", "off")

    tokens       = args[:]
    clean_tokens = []

    i = 0
    while i < len(tokens):
        token = tokens[i]

        if token in gi_flags and i + 1 < len(tokens):
            going_icon = tokens[i + 1]
            i += 2

        elif token in ni_flags and i + 1 < len(tokens):
            notgoing_icon = tokens[i + 1]
            i += 2

        elif token in date_flags and i + 1 < len(tokens):
            date_val = tokens[i + 1]
            # If next token looks like a time (HH:MM), consume it too
            if i + 2 < len(tokens) and re.match(r'^\d{2}:\d{2}$', tokens[i + 2]):
                date_val += " " + tokens[i + 2]
                i += 3
            else:
                i += 2
            event_date = date_val

        elif token in limit_flags and i + 1 < len(tokens):
            total_limit = tokens[i + 1]  # validated by the caller
            i += 2

        elif token in waitlist_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in visibility_words:
            waitlist_visibility_raw = tokens[i + 1].strip().lower()
            i += 2

        elif token in notgoinglist_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in visibility_words:
            notgoing_visibility_raw = tokens[i + 1].strip().lower()
            i += 2

        elif token in clickability_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in clickability_words:
            clickability_raw = tokens[i + 1].strip().lower()
            i += 2

        else:
            clean_tokens.append(token)
            i += 1

    event_name = " ".join(clean_tokens) if clean_tokens else None
    return event_name, going_icon, notgoing_icon, event_date, total_limit, waitlist_visibility_raw, notgoing_visibility_raw, clickability_raw


# ---------------------------------------------------------------------------
# Inline keyboard builder (moved to keyboard.py)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Alias routing system
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Event lifecycle
# ---------------------------------------------------------------------------

async def _message_still_exists(bot, chat_id, message_id) -> bool:
    """
    Checks whether a message is still present in the chat, WITHOUT ever
    touching its own content/keyboard - copies it, then immediately
    deletes the copy. Unlike re-sending its reply_markup (which would
    require reconstructing the exact current keyboard byte-for-byte to
    avoid accidentally altering a still-live event's buttons), this can
    never corrupt the original regardless of what it currently contains.
    Deleting the bot's own freshly-made copy never needs special chat
    admin rights, unlike deleting someone else's message would.
    """
    if not message_id:
        return False
    try:
        copy = await bot.copy_message(chat_id=int(chat_id), from_chat_id=int(chat_id), message_id=int(message_id))
        try:
            await bot.delete_message(chat_id=int(chat_id), message_id=copy.message_id)
        except Exception:
            pass  # copy succeeded (so the original IS alive) - a failed cleanup doesn't change that
        return True
    except Exception:
        return False


@register_hub_command("newevent")
async def newevent(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Creates a new Going/Not-Going event.

    Flags:
        -gi / -goingicon <emoji>
        -ni / -notgoingicon <emoji>
        -date / -d <dd.mm.yyyy> [HH:MM]
        -limit <N> [visible|hidden]   (gated behind event_limit, PRO by default)
    """
    chat_id = await resolve_hub_chat_id(update, context, "newevent", override_chat_id)
    if chat_id is None:
        return
    message  = update.message
    args     = context.args

    if not args:
        await message.reply_text(
            "❌ *Syntax error:* Event name is required\\.",
            parse_mode="MarkdownV2",
        )
        return

    event_name_raw, g_icon, n_icon, date_raw, limit_raw, waitlist_viz_raw, notgoing_viz_raw, clickability_raw = parse_event_args(args)
    going_icon    = g_icon if g_icon else DEFAULT_GOING_ICON
    notgoing_icon = n_icon if n_icon else DEFAULT_NOTGOING_ICON

    # Validate date if supplied
    event_date = None
    if date_raw:
        event_date = parse_event_date(date_raw)
        if event_date is None:
            await message.reply_text(
                "❌ *Invalid date format\\.* Use `dd\\.mm\\.yyyy` or `dd\\.mm\\.yyyy HH:MM`\\.",
                parse_mode="MarkdownV2",
            )
            return

    # -limit is a gated feature (event_limit) - validated BEFORE anything
    # else, so an ungated/invalid flag gets a clear message instead of
    # silently being ignored.
    total_limit_value = None
    if limit_raw is not None:
        total_limit_value = await _validate_limit_flag(message, chat_id, limit_raw)
        if total_limit_value is None:
            return

    # -w/-waitlist is now independent of -limit being given in the SAME
    # command (previously it was a trailing word right after -limit's
    # number) - still gated on the same event_limit feature, since it's
    # the same underlying waitlist mechanic, just usable on its own
    # (e.g. set now, raise the actual -limit later via /editevent).
    waitlist_visibility_value = "hidden"
    if waitlist_viz_raw is not None:
        validated_viz = await _validate_waitlist_visibility_flag(message, chat_id, waitlist_viz_raw)
        if validated_viz is None:
            return
        waitlist_visibility_value = validated_viz

    # -ngl/-notgoinglist is ungated - the Not Going list has always been
    # visible to everyone with no tier restriction, this flag just adds
    # the ability to hide/summarize it, available at every tier.
    notgoing_visibility_value = notgoing_viz_raw if notgoing_viz_raw is not None else "visible"

    # -clc/-clickability is now a gated feature (item 3) - was ungated
    # before, matching -ngl's own reasoning, but is now tier-restricted
    # like -limit/-wl.
    clickability_value = "on"
    if clickability_raw is not None:
        validated_clc = await _validate_clickability_flag(message, chat_id, clickability_raw)
        if validated_clc is None:
            return
        clickability_value = validated_clc

    event_id = str(uuid4())[:8]

    verification_enabled = has_feature(chat_id, "verification")
    add_extra_member_enabled = has_feature(chat_id, "add_extra_member")
    feature_snapshot = json.dumps({
        "verification": verification_enabled,
        "add_extra_member": add_extra_member_enabled,
    })

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT event_id, message_id, name, created_date, created_by_user_id FROM events "
            "WHERE chat_id = ? AND event_status IN (0, 1) ORDER BY ROWID DESC LIMIT 1",
            (chat_id,),
        )
        existing_active = cursor.fetchone()

    if existing_active:
        old_event_id, old_message_id, old_name, old_created_date, old_created_by = existing_active
        if await _message_still_exists(context.bot, chat_id, old_message_id):
            pass  # genuinely still live - keep existing_active, warning shows below as before
        else:
            # Self-healing: the old post was deleted from the chat (by an
            # admin, or the bot lost access) - it can never be interacted
            # with again, so silently close it out instead of nagging about
            # a conflict the user has no way to resolve through it anymore.
            closed_date = now2ddmmyy()
            with get_connection() as conn:
                conn.execute(
                    "UPDATE events SET event_status = -1, closed_date = ? WHERE event_id = ?",
                    (closed_date, old_event_id),
                )
                conn.commit()
            try:
                sheet_target = await get_sheet_for_chat(chat_id)
                ss = await open_spreadsheet(sheet_target)
                if ss:
                    with get_connection() as conn_amt:
                        orphan_amount = headcount_from_rows(conn_amt.execute(
                            "SELECT status, guests FROM event_users WHERE event_id = ?", (old_event_id,)).fetchall())["total"]
                    await mark_event_row_canceled(ss, old_event_id, closed_date, [
                        old_event_id, old_name, old_created_date or "", old_created_by or "",
                        "", closed_date, "CANCELED", orphan_amount,
                    ], amount=orphan_amount)
            except Exception as e:
                logger.error(f"Sheets auto-cancel of orphaned event {old_event_id} failed: {e}")
            existing_active = None  # don't warn - the conflict is already resolved

    try:
        created_date = now2ddmmyy()
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO events
                    (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
                     event_status, event_date, feature_snapshot, total_limit, waitlist_visibility, notgoing_visibility, clickability, created_by_user_id, created_date)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, chat_id, str(message.message_id),
                 event_name_raw, going_icon, notgoing_icon, event_date, feature_snapshot, total_limit_value, waitlist_visibility_value, notgoing_visibility_value, clickability_value,
                 str(update.effective_user.id), created_date),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Failed to save new event: {e}")
        await message.reply_text("❌ Database error: could not create event\\.", parse_mode="MarkdownV2")
        return

    if existing_active:
        await message.reply_text(
            f"{ICON_WARNING} There's already an active event \\(`{escape_markdown(existing_active[2])}`\\) in this chat\\. "
            f"Its post is still clickable for participants, but commands like /waitlist and /editevent now target "
            f"this NEW event instead\\. Consider closing the old one first next time\\.",
            parse_mode="MarkdownV2",
        )

    date_line = f"{ICON_CLOCK} {escape_markdown(event_date)}\n" if event_date else ""
    text = (
        f"*{escape_markdown(event_name_raw)}*\n"
        f"{date_line}\n"
        f"*Going* \\(0\\):\n\n"
        f"*Not Going* \\(0\\):\n"
    )
    keyboard = create_event_keyboard(
        event_id, 0, going_icon, notgoing_icon, [], {},
        verification_enabled=verification_enabled,
        add_extra_member_enabled=add_extra_member_enabled,
    )

    try:
        sent_msg = await richtext.send_post(
            context.bot, chat_id, text, is_hideability_active(str(chat_id)), reply_markup=keyboard
        )
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE events SET message_id = ? WHERE event_id = ?",
                (str(sent_msg.message_id), event_id),
            )
            conn.commit()
    except Exception as e:
        logger.error(f"Failed to send event message: {e}")

    # A new event is now the active one - no other post may keep a Reopen button.
    if is_reopen_active(str(chat_id)):
        context.application.create_task(refresh_reopen_buttons(context.bot, str(chat_id), skip_event_id=event_id))

    # Log to Google Sheets Events tab (premium hubs only - free hubs write
    # nothing to Sheets at all, silently and by design)
    # Columns: EVENT_ID, EVENT_NAME, CREATED_AT, CREATED_BY, EVENT_DATE, CLOSED_AT, STATUS, AMOUNT
    if is_premium(chat_id):
        sheet_target = await get_sheet_for_chat(chat_id)
        if not sheet_target:
            await message.reply_text("Please specify google sheet for save")
        else:
            try:
                ss = await open_spreadsheet(sheet_target)
                ws = await ss.worksheet("Events")
                await ws.append_row([
                    event_id, event_name_raw, created_date, str(update.effective_user.id), event_date or "", "", "OPEN", 0,
                ])
            except Exception as e:
                logger.error(f"Failed to log event creation to Google Sheets: {e}")
                try:
                    await message.reply_text(
                        f"{ICON_WARNING} This event was created, but couldn't be saved to Google Sheets "
                        f"\\({escape_markdown(str(e)[:100])}\\)\\. It'll still work fully in the chat itself\\.",
                        parse_mode="MarkdownV2",
                    )
                except Exception as warn_e:
                    logger.error(f"Also failed to send the Sheets-failure warning itself: {warn_e}")


# ---------------------------------------------------------------------------
# /deleteevent - permanently removes ONE event (DB + Google Sheet + posts)
# ---------------------------------------------------------------------------

DELETEEVENT_LIST_LIMIT = 10
EVENT_STATUS_LABELS = {-1: "CANCELED", 0: "OPEN", 1: "VERIFICATION", 2: "CLOSED"}


def _deletable_events(chat_id, user_id, is_admin) -> list:
    """
    Every event of THIS hub the caller may delete, newest first, as
    (event_id, name, event_status, created_date, created_by_user_id).
    Admins may delete any event; anyone else only the events they created.
    Every button press is validated against this same list, which is also
    what scopes it to the right hub - a stale or forged callback can never
    reach an event belonging to a different hub.
    """
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT event_id, name, event_status, created_date, created_by_user_id "
            "FROM events WHERE chat_id = ? ORDER BY ROWID DESC",
            (str(chat_id),),
        ).fetchall()
    if is_admin:
        return rows
    return [r for r in rows if r[4] is not None and str(r[4]) == str(user_id)]


def _match_events(events, query) -> list:
    """
    Exact event_id first, otherwise a case-insensitive substring of the
    name. Done in Python on purpose: SQLite's LOWER()/LIKE only fold ASCII,
    so a SQL search would silently miss Cyrillic names typed in another case.
    """
    q = query.strip()
    exact = [e for e in events if e[0] == q]
    if exact:
        return exact
    needle = q.casefold()
    return [e for e in events if needle in (e[1] or "").casefold()]


def _event_button_label(event) -> str:
    event_id, name, status, created_date, _creator = event
    name = name or "(no name)"
    if len(name) > 28:
        name = name[:27] + "…"
    day = (created_date or "")[:10] or "?"
    return f"{name} · {day} · {EVENT_STATUS_LABELS.get(status, '?')}"


def _events_picker_markup(chat_id, events) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(_event_button_label(e), callback_data=f"delevpick_{chat_id}:{e[0]}")]
        for e in events[:DELETEEVENT_LIST_LIMIT]
    ]
    rows.append([InlineKeyboardButton("✖ Close", callback_data=f"delevno_{chat_id}")])
    return InlineKeyboardMarkup(rows)


def _delete_confirmation(chat_id, event_id):
    """(text, markup) for the "are you sure" screen, or None if the event is gone."""
    with get_connection() as conn:
        ev = conn.execute(
            "SELECT name, event_status, created_date FROM events WHERE chat_id = ? AND event_id = ?",
            (str(chat_id), event_id),
        ).fetchone()
        if not ev:
            return None
        users_n = conn.execute("SELECT COUNT(*) FROM event_users WHERE event_id = ?", (event_id,)).fetchone()[0]
        shares_n = conn.execute("SELECT COUNT(*) FROM event_shares WHERE event_id = ?", (event_id,)).fetchone()[0]
    name, status, created_date = ev
    name_md = escape_markdown(name or "(no name)")
    id_md = escape_markdown(event_id)
    day_md = escape_markdown((created_date or "")[:10] or "?")
    status_md = escape_markdown(EVENT_STATUS_LABELS.get(status, "?"))
    posts_md = "its post in this chat"
    if shares_n:
        posts_md += f" and {shares_n} shared post\\(s\\)"
    text = (
        "🗑 *Delete this event?*\n\n"
        f"*{name_md}*\n"
        f"ID `{id_md}` · created {day_md} · {status_md}\n\n"
        "This will permanently remove:\n"
        f"• the event and its {users_n} participant record\\(s\\) from the database\n"
        f"• {posts_md} \\(best effort\\)\n"
        "• its rows in the Events / Actions / EventUsers tabs of the Google Sheet \\(if one is connected\\)\n\n"
        "⚠️ This cannot be undone\\."
    )
    markup = InlineKeyboardMarkup([[
        InlineKeyboardButton("🗑 Yes, delete forever", callback_data=f"delevyes_{chat_id}:{event_id}"),
        InlineKeyboardButton("↩️ Cancel", callback_data=f"delevno_{chat_id}"),
    ]])
    return text, markup


async def _perform_event_deletion(context, chat_id, event_id) -> str:
    """
    Does the actual removal and returns the MarkdownV2 result text.
    Order matters: the Google Sheet goes FIRST - it's the step that can fail
    for outside reasons (credentials, quota, network), and if it does,
    NOTHING is deleted anywhere, so there is never a half-deleted event
    whose Sheet rows can no longer be tied to anything in the DB. Only then
    the DB rows (one transaction), and last the Telegram posts (best effort -
    they may already be gone or too old for the bot to delete).
    """
    with get_connection() as conn:
        ev = conn.execute(
            "SELECT name, message_id FROM events WHERE chat_id = ? AND event_id = ?",
            (str(chat_id), event_id),
        ).fetchone()
        if not ev:
            return "That event no longer exists\\."
        shares = conn.execute(
            "SELECT chat_id, message_id FROM event_shares WHERE event_id = ?", (event_id,)
        ).fetchall()
        users_n = conn.execute("SELECT COUNT(*) FROM event_users WHERE event_id = ?", (event_id,)).fetchone()[0]
    name, main_message_id = ev
    name_md = escape_markdown(name or "(no name)")
    id_md = escape_markdown(event_id)

    # Held across the Sheet cleanup + DB delete so a click that lands in
    # between can't write a fresh Actions row for an event that's going away.
    async with get_event_lock(event_id):
        try:
            sheet_counts = await delete_event_from_sheet(chat_id, event_id)
        except Exception as e:
            logger.error(f"/deleteevent: Sheets cleanup failed for {event_id}: {e}")
            reason = escape_markdown(str(e)[:150])
            return (
                f"❌ *Nothing was deleted*\\. The Google Sheet couldn't be cleaned up \\({reason}\\)\\. "
                "Fix the Sheets connection and run /deleteevent again\\."
            )
        with get_connection() as conn:
            conn.execute("DELETE FROM event_users WHERE event_id = ?", (event_id,))
            conn.execute("DELETE FROM event_shares WHERE event_id = ?", (event_id,))
            conn.execute("DELETE FROM events WHERE event_id = ?", (event_id,))
            conn.commit()

    # Deleting the active event frees the hub: the closed events may get their Reopen button back.
    if is_reopen_active(str(chat_id)):
        context.application.create_task(refresh_reopen_buttons(context.bot, str(chat_id)))

    targets = [(c, m) for c, m in [(chat_id, main_message_id)] + list(shares) if c and m]
    removed = 0
    for target_chat, target_message in targets:
        try:
            await context.bot.delete_message(chat_id=int(target_chat), message_id=int(target_message))
            removed += 1
        except Exception:
            pass  # already deleted, too old for Telegram to allow, or access lost

    if sheet_counts is None:
        sheet_line = "• Google Sheet: not connected for this chat \\- nothing to clean"
    else:
        total_rows = sum(sheet_counts.values())
        breakdown = escape_markdown(", ".join(f"{tab} {n}" for tab, n in sheet_counts.items()))
        sheet_line = f"• Google Sheet: {total_rows} row\\(s\\) removed \\({breakdown}\\)"
    posts_line = f"• Telegram posts: {removed} of {len(targets)} removed"
    if removed < len(targets):
        posts_line += " \\(the rest were already gone, too old for Telegram to let the bot delete, or the bot lost access\\)"
    return (
        f"✅ Deleted *{name_md}* \\(`{id_md}`\\)\n"
        f"• Database: the event and {users_n} participant record\\(s\\)\n"
        f"{sheet_line}\n"
        f"{posts_line}"
    )


@register_hub_command("deleteevent")
async def deleteevent(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    /deleteevent                      - latest 10 events of this hub, as buttons
    /deleteevent <part of name | id>  - finds by exact event_id, else by name
                                        (case-insensitive); a single match goes
                                        straight to the confirmation screen
    Always asks for confirmation before anything is removed. Admins may
    delete any event of the hub, other members only events they created.
    """
    chat_id = await resolve_hub_chat_id(update, context, "deleteevent", override_chat_id)
    if chat_id is None:
        return
    if not await require_feature(update, "deleteevent", "/deleteevent", chat_id):
        return
    user = update.effective_user
    is_admin = await is_real_admin(context.bot, chat_id, user, message=update.message)
    events = _deletable_events(chat_id, user.id, is_admin)
    query = " ".join(context.args).strip() if context.args else ""

    if not events:
        text = (
            "No events found in this chat\\." if is_admin
            else "You can only delete events you created, and you haven't created any in this chat\\."
        )
        await update.message.reply_text(text, parse_mode="MarkdownV2")
        return

    if query:
        matches = _match_events(events, query)
        if not matches:
            await update.message.reply_text(
                f"No event matching `{escape_markdown(query)}` among the events you can delete\\.",
                parse_mode="MarkdownV2",
            )
            return
        if len(matches) == 1:
            built = _delete_confirmation(chat_id, matches[0][0])
            if built is None:
                await update.message.reply_text("That event no longer exists\\.", parse_mode="MarkdownV2")
                return
            text, markup = built
            await update.message.reply_text(text, parse_mode="MarkdownV2", reply_markup=markup)
            return
        header = f"Several events match `{escape_markdown(query)}` \\- pick one:"
        shown = matches
    else:
        header = "Pick the event to delete:"
        shown = events

    footer = ""
    if len(shown) > DELETEEVENT_LIST_LIMIT:
        footer = (
            f"\n\nShowing the latest {DELETEEVENT_LIST_LIMIT} of {len(shown)}\\. "
            "Add part of the name or the event ID after /deleteevent to find a specific one\\."
        )
    await update.message.reply_text(
        header + footer, parse_mode="MarkdownV2", reply_markup=_events_picker_markup(chat_id, shown)
    )


async def deleteevent_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Buttons of /deleteevent:  delevpick_<hub>:<event> (show confirmation),
    delevyes_<hub>:<event> (really delete), delevno_<hub> (dismiss).
    Anyone in the chat can press a button on the bot's message, so the
    clicker's right to delete is re-checked on EVERY press, scoped to the
    hub carried in the callback.
    """
    query = update.callback_query
    prefix, _, payload = query.data.partition("_")
    chat_id, _, event_id = payload.partition(":")
    user = update.effective_user

    if not await require_feature(update, "deleteevent", "/deleteevent", chat_id):
        await query.answer()  # a silent denial must still dismiss the button's loading spinner
        return

    is_admin = await is_real_admin(context.bot, chat_id, user, message=query.message)
    events = _deletable_events(chat_id, user.id, is_admin)
    if not events:
        await query.answer("⛔ You can't delete events here.", show_alert=True)
        return

    if prefix == "delevno":
        await query.answer()
        await query.edit_message_text("Cancelled - nothing was deleted.")
        return

    if not any(e[0] == event_id for e in events):
        await query.answer("⛔ You can't delete this event, or it no longer exists.", show_alert=True)
        return
    await query.answer()

    if prefix == "delevpick":
        built = _delete_confirmation(chat_id, event_id)
        if built is None:
            await query.edit_message_text("That event no longer exists.")
            return
        text, markup = built
        await query.edit_message_text(text, parse_mode="MarkdownV2", reply_markup=markup)
    elif prefix == "delevyes":
        result = await _perform_event_deletion(context, chat_id, event_id)
        try:
            await query.edit_message_text(result, parse_mode="MarkdownV2")
        except Exception as e:
            # The deletion already happened - never leave the admin staring
            # at a stale confirmation screen because the summary didn't render.
            logger.error(f"/deleteevent: couldn't render the result message: {e}")
            try:
                await query.edit_message_text("✅ Event deleted.")
            except Exception:
                pass


@register_hub_command("editevent")
async def editevent(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Edits name, icons, or date of the current chat's active event.
    Only provided flags are updated; omitted ones keep their existing values.
    """
    chat_id = await resolve_hub_chat_id(update, context, "editevent", override_chat_id)
    if chat_id is None:
        return
    args    = context.args
    if not args:
        await update.message.reply_text(
            "❌ *Syntax error:* Provide at least one value to update\\.", parse_mode="MarkdownV2"
        )
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT event_id, name, going_icon, notgoing_icon, event_date, total_limit, waitlist_visibility, notgoing_visibility, clickability
            FROM events
            WHERE chat_id = ? AND event_status IN (0, 1)
            ORDER BY ROWID DESC LIMIT 1
            """,
            (chat_id,),
        )
        row = cursor.fetchone()
        if not row:
            await update.message.reply_text(
                "❌ No active event found to edit\\.", parse_mode="MarkdownV2"
            )
            return

        event_id, current_name, current_gi, current_ni, current_date, current_limit, current_waitlist_visibility, current_notgoing_visibility, current_clickability = row
        new_name, new_gi, new_ni, date_raw, limit_raw, waitlist_viz_raw, notgoing_viz_raw, clickability_raw = parse_event_args(args)

        updated_name = new_name   if new_name   else current_name
        updated_gi   = new_gi     if new_gi     else current_gi
        updated_ni   = new_ni     if new_ni     else current_ni

        # Date: update only if -date was explicitly supplied
        updated_date = current_date
        if date_raw is not None:
            parsed = parse_event_date(date_raw)
            if parsed is None:
                await update.message.reply_text(
                    "❌ *Invalid date format\\.* Use `dd\\.mm\\.yyyy` or `dd\\.mm\\.yyyy HH:MM`\\.",
                    parse_mode="MarkdownV2",
                )
                return
            updated_date = parsed

        # -limit is gated behind event_limit, same as newevent. Only if
        # -limit was explicitly supplied.
        updated_limit = current_limit
        updated_waitlist_visibility = current_waitlist_visibility
        updated_notgoing_visibility = current_notgoing_visibility
        updated_clickability = current_clickability
        promotions_to_announce = []  # [(chat_id, username, user_id, is_guest), ...] - sent after commit

        # -w/-waitlist can now be set independently of -limit in the SAME
        # command (previously it was only readable as a trailing word
        # right after -limit's number) - still requires event_limit,
        # since it's the same underlying waitlist mechanic.
        if waitlist_viz_raw is not None:
            validated_viz = await _validate_waitlist_visibility_flag(update.message, chat_id, waitlist_viz_raw)
            if validated_viz is None:
                return
            updated_waitlist_visibility = validated_viz

        # -ngl/-notgoinglist is ungated, same as newevent.
        if notgoing_viz_raw is not None:
            updated_notgoing_visibility = notgoing_viz_raw

        # -clc/-clickability is now a gated feature (item 3).
        if clickability_raw is not None:
            validated_clc = await _validate_clickability_flag(update.message, chat_id, clickability_raw)
            if validated_clc is None:
                return
            updated_clickability = validated_clc

        if limit_raw is not None:
            validated = await _validate_limit_flag(update.message, chat_id, limit_raw)
            if validated is None:
                return

            # Reject lowering the limit below the event's current combined
            # headcount (main group + every share) - the old limit is kept
            # unchanged rather than silently accepting an inconsistent state.
            # Single unified query across the whole event_id - Variant B
            # means the master hub's own participants live in event_users
            # too (chat_id=main_chat_id), so this one query already covers
            # everyone.
            cursor.execute(
                "SELECT COALESCE(SUM(1 + guests), 0) FROM event_users WHERE event_id = ? AND status = 'going'",
                (event_id,),
            )
            current_headcount = cursor.fetchone()[0]

            if validated < current_headcount:
                await update.message.reply_text(
                    f"{ICON_WARNING} `\\-limit {validated}` is below the current headcount \\({current_headcount}\\) "
                    f"across the main group and every share combined \\- the limit was left unchanged at {current_limit}\\.",
                    parse_mode="MarkdownV2",
                )
                return

            updated_limit = validated

            # Limit was raised: promote FIFO (oldest first, globally across
            # every chat's waitlist entries) until either the waitlist is
            # empty or headcount reaches the new limit.
            free_slots = updated_limit - current_headcount
            if free_slots > 0:
                cursor.execute("SELECT waitlist_data FROM events WHERE event_id = ?", (event_id,))
                (waitlist_raw,) = cursor.fetchone()
                waitlist = json.loads(waitlist_raw or "[]")
                waitlist.sort(key=lambda e: e.get("timestamp", ""))

                slots_left = free_slots
                remaining_waitlist = list(waitlist)
                for entry in waitlist:
                    if slots_left <= 0:
                        break
                    p_chat_id = entry["chat_id"]
                    p_username = entry["username"]
                    p_user_id = entry["user_id"]

                    if entry.get("is_guest"):
                        cursor.execute(
                            "SELECT status, guests FROM event_users WHERE event_id = ? AND chat_id = ? AND user_id = ?",
                            (event_id, p_chat_id, p_user_id),
                        )
                        owner_row = cursor.fetchone()
                        still_going = bool(owner_row and owner_row[0] == "going")
                        if still_going:
                            cursor.execute(
                                "UPDATE event_users SET guests = ? WHERE event_id = ? AND chat_id = ? AND user_id = ?",
                                (owner_row[1] + 1, event_id, p_chat_id, p_user_id),
                            )
                        else:
                            # Owner is no longer going - discard this stale
                            # guest-slot entry WITHOUT spending a slot from
                            # the budget, and move on to the next candidate.
                            remaining_waitlist.remove(entry)
                            continue
                    else:
                        cursor.execute(
                            "INSERT OR REPLACE INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) VALUES (?, ?, ?, ?, ?, ?, 'going', 0)",
                            (event_id, p_chat_id, p_user_id, p_username, entry.get("first_name"), entry.get("last_name")),
                        )

                    remaining_waitlist.remove(entry)
                    promotions_to_announce.append((p_chat_id, p_username, p_user_id, entry.get("is_guest", False)))
                    slots_left -= 1

                cursor.execute(
                    "UPDATE events SET waitlist_data = ? WHERE event_id = ?",
                    (json.dumps(remaining_waitlist), event_id),
                )

        cursor.execute(
            """
            UPDATE events
            SET name = ?, going_icon = ?, notgoing_icon = ?, event_date = ?, total_limit = ?, waitlist_visibility = ?, notgoing_visibility = ?, clickability = ?
            WHERE event_id = ?
            """,
            (updated_name, updated_gi, updated_ni, updated_date, updated_limit, updated_waitlist_visibility, updated_notgoing_visibility, updated_clickability, event_id),
        )
        conn.commit()

    for p_chat_id, p_username, p_user_id, p_is_guest in promotions_to_announce:
        try:
            await context.bot.send_message(
                chat_id=int(p_chat_id),
                text=_promotion_announcement_text(p_chat_id, p_username, p_user_id, p_is_guest),
                parse_mode="MarkdownV2",
            )
        except Exception as e:
            logger.error(f"editevent limit-raise promotion announcement failed for chat {p_chat_id}: {e}")

    await update.message.reply_text(
        "⚙️ *Event updated\\. Refreshing views\\.*", parse_mode="MarkdownV2"
    )
    context.application.create_task(schedule_view_refresh(context, event_id))

    # Sync updated name/date to Google Sheets Events tab
    try:
        sheet_target = await get_sheet_for_chat(chat_id)
        if not sheet_target:
            return
        ss = await open_spreadsheet(sheet_target)
        ws = await ss.worksheet("Events")
        records = await ws.get_all_records()
        for idx, r in enumerate(records, start=2):
            if str(r.get("EVENT_ID")) == str(event_id):
                # Column B = EVENT_NAME (2nd column), Column E = EVENT_DATE (5th column)
                if new_name is not None:
                    await ws.update(f"B{idx}", [[updated_name]])
                if date_raw is not None:
                    await ws.update(f"E{idx}", [[updated_date or ""]])
                break
    except Exception as e:
        logger.error(f"Failed to sync event update to Google Sheets: {e}")


@register_hub_command("notify")
async def notify(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Pings all active users who haven't responded to the current event yet.
    Usage: /notify [text_msg]
    """
    chat_id = await resolve_hub_chat_id(update, context, "notify", override_chat_id)
    if chat_id is None:
        return
    message = update.message
    args = context.args

    # Get custom message if provided
    text_msg = " ".join(args) if args else ""

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT event_id, name
            FROM events
            WHERE chat_id = ? AND event_status = 0
            ORDER BY ROWID DESC LIMIT 1
            """,
            (chat_id,),
        )
        event_row = cursor.fetchone()
        if not event_row:
            await message.reply_text(
                "❌ No active event found\\.", parse_mode="MarkdownV2"
            )
            return

        event_id, event_name = event_row
        conn.commit()

        cursor.execute(
            "SELECT username FROM event_users WHERE event_id = ? AND chat_id = ? AND status IN ('going', 'notgoing')",
            (event_id, chat_id),
        )
        decided_users = {r[0] for r in cursor.fetchall()}

        cursor.execute(
            "SELECT username, user_id FROM main_group_users WHERE chat_id = ? AND status = 'active'", (chat_id,)
        )
        all_active = cursor.fetchall()

    if not all_active:
        await message.reply_text(
            f"{ICON_STATS} No active users tracked in this chat\\.", parse_mode="MarkdownV2"
        )
        return

    pending = []
    for uname, uid in all_active:
        if uname and uname not in decided_users:
            pending.append(f"• {_mention_link(chat_id, uname, uid)}")

    if not pending:
        await message.reply_text(
            "✅ All registered users have already responded\\.", parse_mode="MarkdownV2"
        )
        return

    if text_msg:
        header = f"{ICON_NOTIFY} {escape_markdown(event_name)}: {escape_markdown(text_msg)}\n_Please submit your status_\n\n"
    else:
        header = f"{ICON_NOTIFY} {escape_markdown(event_name)}\n_Please submit your status_\n\n"
    users_list = "\n".join(pending)
    await context.bot.send_message(chat_id=chat_id, text=header + users_list, parse_mode="MarkdownV2")

    # If called from a DM, the ping above went to the group, not here -
    # give the caller SOME confirmation in their own DM, otherwise
    # they'd see nothing happen at all from their end.
    if update.effective_chat.type == "private":
        await message.reply_text(
            f"✅ Pinged {len(pending)} pending user\\(s\\) in the group\\.", parse_mode="MarkdownV2"
        )


# ---------------------------------------------------------------------------
# Event sharing
# ---------------------------------------------------------------------------

def parse_shareevent_args(args: list):
    """
    Parses arguments for /shareevent.

    Supported flags
    ───────────────
    -mgl / -maingoinglist visible|hidden|onlycount – Going list visibility
        for this specific share (defaults to onlycount, matching the
        pre-existing default before this flag was introduced).
    -sngl / -sharenotgoinglist visible|hidden|onlycount – Not Going list
        visibility override for this share; None if omitted (inherits
        the event's own -ngl setting).
    -swl / -sharewaitlist visible|hidden|onlycount – Waitlist visibility
        override for this share; None if omitted (inherits the event's
        own -wl setting).
    -clc / -clickability on|off – whether names are clickable mentions
        in this specific share's post; None if omitted (inherits the
        event's own -clc setting).

    The first token that isn't consumed by one of the flags above is
    the target (alias or chat_id) - order-independent, so flags can
    appear before or after it.

    Returns: (target_input, mode, share_notgoing_viz, share_waitlist_viz, share_clickability)
    target_input is None if no target token was found at all (the
    caller's job to reject that as a syntax error). mode is always one
    of "-visible"/"-hidden"/"-onlycount" (never None).
    """
    mgl_flags = {"-mgl", "-maingoinglist"}
    sngl_flags = {"-sngl", "-sharenotgoinglist"}
    swl_flags = {"-swl", "-sharewaitlist"}
    clc_flags = {"-clc", "-clickability"}
    visibility_words = ("visible", "hidden", "onlycount")
    clickability_words = ("on", "off")

    target_input = None
    mode = "-onlycount"
    share_notgoing_viz = None
    share_waitlist_viz = None
    share_clickability = None

    tokens = args[:]
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in mgl_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in visibility_words:
            mode = f"-{tokens[i + 1].strip().lower()}"
            i += 2
        elif token in sngl_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in visibility_words:
            share_notgoing_viz = tokens[i + 1].strip().lower()
            i += 2
        elif token in swl_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in visibility_words:
            share_waitlist_viz = tokens[i + 1].strip().lower()
            i += 2
        elif token in clc_flags and i + 1 < len(tokens) and tokens[i + 1].strip().lower() in clickability_words:
            share_clickability = tokens[i + 1].strip().lower()
            i += 2
        elif target_input is None:
            target_input = token.strip()
            i += 1
        else:
            i += 1

    return target_input, mode, share_notgoing_viz, share_waitlist_viz, share_clickability


@register_hub_command("shareevent")
async def shareevent(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Forwards a synced sub-view of the active event to a child group/channel.
    All error messages route back to the main hub group.
    """
    main_hub_chat_id = await resolve_hub_chat_id(update, context, "shareevent", override_chat_id)
    if main_hub_chat_id is None:
        return
    user_id          = update.effective_user.id
    args             = context.args

    if len(args) < 1:
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="❌ *Syntax error:* `/shareevent [target_alias/id] [-mgl visible|hidden|onlycount] "
                 "[-sngl visible|hidden|onlycount] [-swl visible|hidden|onlycount] [-clc on|off]`",
            parse_mode="MarkdownV2",
        )
        return

    target_input, mode, share_notgoing_viz, share_waitlist_viz, share_clickability = parse_shareevent_args(args)

    if target_input is None:
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="❌ *Syntax error:* `/shareevent [target_alias/id] [-mgl visible|hidden|onlycount] "
                 "[-sngl visible|hidden|onlycount] [-swl visible|hidden|onlycount] [-clc on|off]`",
            parse_mode="MarkdownV2",
        )
        return

    # -clc/-clickability is now a gated feature (item 3).
    if share_clickability is not None and not has_feature(main_hub_chat_id, "clickability"):
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text=f"{ICON_WARNING} `\\-clc`/`\\-clickability` requires a higher tier\\. Contact the bot owner to upgrade\\.",
            parse_mode="MarkdownV2",
        )
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT event_id, name, event_status, going_icon, notgoing_icon, total_limit
            FROM events
            WHERE chat_id = ? AND event_status IN (0, 1)
            ORDER BY ROWID DESC LIMIT 1
            """,
            (str(main_hub_chat_id),),
        )
        event_row = cursor.fetchone()
        if not event_row:
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text="❌ No active event found for this group\\.",
                parse_mode="MarkdownV2",
            )
            return

        event_id, name, event_status, going_icon, notgoing_icon, total_limit = event_row

        if total_limit is not None:
            conn.commit()
            cursor.execute(
                "SELECT COALESCE(SUM(1 + guests), 0) FROM event_users WHERE event_id = ? AND status = 'going'",
                (event_id,),
            )
            current_headcount = cursor.fetchone()[0]
            if current_headcount >= total_limit:
                await context.bot.send_message(
                    chat_id=main_hub_chat_id,
                    text=f"{ICON_WARNING} This event is already at its `\\-limit` capacity \\({total_limit}\\) "
                         f"across the main group and every share combined \\- sharing to a new "
                         f"group/channel is blocked while it's full\\.",
                    parse_mode="MarkdownV2",
                )
                return

        cursor.execute(
            "SELECT chat_id FROM sub_chats WHERE alias = ? AND (owner_chat_id = ? OR owner_chat_id IS NULL)",
            (target_input.lower(), str(main_hub_chat_id)),
        )
        alias_row        = cursor.fetchone()
        target_chat_raw  = alias_row[0] if alias_row else target_input

        if str(target_chat_raw) == str(main_hub_chat_id):
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text=f"{ICON_WARNING} Cannot share an event to the same group that owns it\\.",
                parse_mode="MarkdownV2",
            )
            return

        share_limit = get_feature_limit_for_chat(main_hub_chat_id, "shareevent")
        if share_limit is not None:
            cursor.execute(
                """
                SELECT COUNT(*) FROM event_shares es
                JOIN events e ON es.event_id = e.event_id
                WHERE e.chat_id = ? AND es.chat_id = ?
                """,
                (str(main_hub_chat_id), str(target_chat_raw)),
            )
            (share_count,) = cursor.fetchone()
            if share_count >= share_limit:
                await context.bot.send_message(
                    chat_id=main_hub_chat_id,
                    text=f"You've reached the /shareevent limit for this target ({share_limit}). "
                         f"Contact the bot owner to raise or remove it.",
                )
                return

        cursor.execute(
            "SELECT message_id FROM event_shares WHERE event_id = ? AND chat_id = ?",
            (event_id, str(target_chat_raw)),
        )
        if cursor.fetchone():
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text=f"{ICON_WARNING} This group or channel has already been added\\.",
                parse_mode="MarkdownV2",
            )
            return

    try:
        if str(target_chat_raw).lstrip("-").isdigit():
            target_chat_api = int(target_chat_raw)
        else:
            target_chat_api = target_chat_raw
    except ValueError:
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="🔍 Group or channel not found\\.",
            parse_mode="MarkdownV2",
        )
        return

    try:
        target_chat_obj = await context.bot.get_chat(target_chat_api)
        chat_type_flag  = "channel" if target_chat_obj.type == "channel" else "group"
    except BadRequest as br:
        logger.error(f"shareevent get_chat: {br}")
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="🔍 Chat not found or bot is not a member\\.",
            parse_mode="MarkdownV2",
        )
        return
    except Exception as e:
        logger.error(f"shareevent get_chat unexpected: {e}")
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text=f"{ICON_WARNING} Unexpected error reaching target chat\\.",
            parse_mode="MarkdownV2",
        )
        return

    try:
        bot_member = await context.bot.get_chat_member(chat_id=target_chat_api, user_id=context.bot.id)
        if bot_member.status in ["left", "kicked"]:
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text="🤖 Bot is not a member of that chat\\. Add and promote it to admin first\\.",
                parse_mode="MarkdownV2",
            )
            return
        if bot_member.status not in ["administrator", "creator"]:
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text="🤖 Bot is in the chat but not an admin\\. Please promote it\\.",
                parse_mode="MarkdownV2",
            )
            return
    except Exception as e:
        logger.error(f"shareevent bot privileges check: {e}")
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="🤖 Could not verify bot status in target chat\\.",
            parse_mode="MarkdownV2",
        )
        return

    if user_id == GROUP_ANONYMOUS_BOT_ID:
        # Telegram genuinely never reveals who's behind an anonymous post,
        # so we can't run the SAME per-user "are you an admin of the
        # TARGET chat" check below for them - but "Remain Anonymous" is
        # itself an admin-only toggle (set in the group's own Admin
        # Rights panel; a regular member has no way to enable it,
        # spoofed or otherwise), so an anonymous caller is, by Telegram's
        # own enforcement, guaranteed to already be a real admin of THIS
        # hub. Trust that and skip straight to sharing - the bot's own
        # admin status in the target chat (already checked above,
        # unconditionally) remains the one hard requirement either way.
        pass
    else:
        try:
            user_member = await context.bot.get_chat_member(chat_id=target_chat_api, user_id=user_id)
            if user_member.status in ["left", "kicked"]:
                await context.bot.send_message(
                    chat_id=main_hub_chat_id,
                    text=f"{ICON_ADMIN_ONLY} You are not a member of that chat\\.",
                    parse_mode="MarkdownV2",
                )
                return
            if user_member.status not in ["administrator", "creator"]:
                await context.bot.send_message(
                    chat_id=main_hub_chat_id,
                    text=f"{ICON_ADMIN_ONLY} You need admin rights in the target chat to share there\\.",
                    parse_mode="MarkdownV2",
                )
                return
        except Exception as e:
            logger.error(f"shareevent user check: {e}")
            await context.bot.send_message(
                chat_id=main_hub_chat_id,
                text=f"{ICON_WARNING} Could not verify your membership in the target chat\\.",
                parse_mode="MarkdownV2",
            )
            return

    try:
        sent = await richtext.send_post(
            context.bot, target_chat_api,
            f"{ICON_SHARED} *{escape_markdown(name)}*\n_Synchronising\\.\\.\\._",
            is_hideability_active(str(main_hub_chat_id)),
        )
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR REPLACE INTO event_shares
                    (event_id, chat_id, message_id, share_mode, chat_type, share_notgoing_visibility, share_waitlist_visibility, share_clickability)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, str(target_chat_api), str(sent.message_id), mode, chat_type_flag, share_notgoing_viz, share_waitlist_viz, share_clickability),
            )
            conn.commit()
        target_display_name = target_input if alias_row else (target_chat_obj.title or str(target_chat_api))
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text=f"🚀 Event shared successfully to {escape_markdown(target_display_name)}\\.",
            parse_mode="MarkdownV2",
        )
    except Exception as e:
        logger.error(f"shareevent send failed: {e}")
        await context.bot.send_message(
            chat_id=main_hub_chat_id,
            text="❌ Failed to send the event to the target chat\\.",
            parse_mode="MarkdownV2",
        )
        return

    context.application.create_task(schedule_view_refresh(context, event_id))


# ---------------------------------------------------------------------------
# @everyone tracking
# ---------------------------------------------------------------------------

async def track_everyone_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Responds to @everyone by mentioning all active tracked users."""
    message = update.effective_message
    if not message or not message.text:
        return
    if "@everyone" not in message.text:
        return

    chat_id = str(update.effective_chat.id)
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT username FROM main_group_users WHERE chat_id = ? AND status = 'active'", (chat_id,)
        )
        rows = cursor.fetchall()

    mentions = [f"@{r[0]}" for r in rows if r[0]]
    if not mentions:
        return

    chunk_size = 5
    for i in range(0, len(mentions), chunk_size):
        await message.reply_text(" ".join(mentions[i:i + chunk_size]))



# ---------------------------------------------------------------------------
# Extra player input handler
# ---------------------------------------------------------------------------

def _find_tracked_person(cursor, candidate_chat_ids, typed):
    """
    Looks a typed username (or numeric user id) up in main_group_users, chat by chat in the order given - the
    first chat that knows the person wins. Per chat: the exact username first (the common case), then a
    forgiving pass: case-insensitive - done in Python, because SQLite's LOWER() ignores non-ASCII letters, so a
    Cyrillic name would never match - and by numeric user id.
    Returns (chat_id, user_id, stored_username) or None.
    """
    typed_cf = typed.casefold()
    typed_is_id = typed.isascii() and typed.lstrip("-").isdigit()
    for cid in candidate_chat_ids:
        cursor.execute(
            "SELECT user_id, username FROM main_group_users WHERE chat_id = ? AND username = ?", (cid, typed),
        )
        row = cursor.fetchone()
        if row and row[0]:
            return cid, row[0], row[1]
        cursor.execute("SELECT user_id, username FROM main_group_users WHERE chat_id = ?", (cid,))
        for uid, uname in cursor.fetchall():
            if uid and ((uname and uname.casefold() == typed_cf) or (typed_is_id and str(uid) == typed)):
                return cid, uid, uname or typed
    return None


async def handle_extra_player_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Handles raw text when an admin is expected to type an extra player's username
    during verification mode (event_status == 1).
    """
    prompt = pop_extra_player_prompt(update, context)
    if prompt is None:
        return
    event_id = prompt["event_id"]
    chat_id  = str(update.effective_chat.id)
    raw_text = update.message.text.strip()

    if not await is_real_admin(context.bot, update.effective_chat.id, update.effective_user, message=update.message):
        return

    target_username = raw_text.lstrip('@').strip()
    if not target_username:
        await update.message.reply_text("❌ Invalid username.")
        return

    resolved = False
    lock = get_event_lock(event_id)
    async with lock:
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT chat_id FROM events WHERE event_id = ?", (event_id,))
                event_row = cursor.fetchone()
                if event_row is None:
                    return
                hub_chat_id = event_row[0]


                # Every chat this event can see: the hub itself, every chat it has been shared to, AND every chat
                # the hub MONITORS. The person is very often a member of a monitored child chat only - and that
                # chat need not be one this event was shared to; the search used to stop at the shares, so such a
                # person was never found and ended up in the hub's list as plain text.
                cursor.execute("SELECT chat_id FROM event_shares WHERE event_id = ?", (event_id,))
                shared_chat_ids = [str(r[0]) for r in cursor.fetchall()]
                cursor.execute(
                    "SELECT chat_id FROM sub_chats WHERE owner_chat_id = ? AND is_monitored = 1", (str(hub_chat_id),),
                )
                monitored_chat_ids = [str(r[0]) for r in cursor.fetchall()]
                candidate_chat_ids = list(dict.fromkeys([str(hub_chat_id)] + shared_chat_ids + monitored_chat_ids))

                found = _find_tracked_person(cursor, candidate_chat_ids, target_username)
                resolved = found is not None
                if found:
                    resolved_chat_id, user_id, display_username = found
                else:
                    # Not tracked in any chat relevant to this event - fall back to the admin's own chat_id,
                    # using the raw username as the identifying key since there's no real id to attach this to.
                    resolved_chat_id, user_id, display_username = chat_id, target_username, target_username

                # Already in this event (e.g. they voted from a child chat)? Reuse that row - a second one
                # would count the same person twice.
                cursor.execute(
                    "SELECT chat_id, status FROM event_users WHERE event_id = ? AND user_id = ?",
                    (event_id, str(user_id)),
                )
                prior = cursor.fetchall()
                if prior:
                    resolved_chat_id = next((r[0] for r in prior if r[1] == "going"), prior[0][0])

                cursor.execute(
                    "SELECT status, guests FROM event_users WHERE event_id = ? AND chat_id = ? AND user_id = ?",
                    (event_id, resolved_chat_id, str(user_id)),
                )
                existing = cursor.fetchone()
                if not existing or existing[0] != "going":
                    cursor.execute(
                        "INSERT OR REPLACE INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES (?, ?, ?, ?, 'going', ?)",
                        (event_id, resolved_chat_id, user_id, display_username, existing[1] if existing else 0),
                    )

                conn.commit()
        except Exception as e:
            logger.error(f"Extra player DB failure: {e}")
            return

    try:
        await update.message.delete()
    except Exception:
        pass

    if not resolved:
        try:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=(
                    f"{ICON_WARNING} `{escape_markdown(target_username)}` isn't known in this group, in the chats this "
                    f"event is shared to, or in the chats it monitors \\- added as plain text\\. They are matched to "
                    f"their own chat once the bot has seen them \\(joined while it was running, or used a button\\)\\."
                ),
                parse_mode="MarkdownV2",
            )
        except Exception as e:
            logger.error(f"Extra player 'not found' notice failed: {e}")

    try:
        sheet_target = await get_sheet_for_chat(chat_id)
        if sheet_target:
            ss           = await open_spreadsheet(sheet_target)
            ws           = await ss.worksheet("Actions")
            # Record the person who clicked the button, not the added player. An anonymous admin's typed message
            # comes from GroupAnonymousBot - the real clicker was remembered together with the prompt.
            if prompt["actor_id"] is not None:
                user_raw, actor_id = prompt["actor_name"] or str(prompt["actor_id"]), prompt["actor_id"]
            else:
                user_raw = update.effective_user.username if update.effective_user.username else update.effective_user.first_name
                actor_id = update.effective_user.id
            await ws.append_row([
                event_id, "ADD_EXTRA_PLAYER", user_raw, str(actor_id), now2ddmmyy(), str(chat_id),
            ])
    except Exception as e:
        logger.error(f"Sheets extra player log failed: {e}")

    context.application.create_task(schedule_view_refresh(context, event_id))


# ---------------------------------------------------------------------------
# Waitlist
# ---------------------------------------------------------------------------

@register_hub_command("waitlist")
async def waitlist_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Shows the waitlist for the most recently created event in whichever
    hub this command's own chat belongs to. Scoped by WHERE it's called
    from, same rule as the Waitlist section rendered inside a post:
      - Main hub: every entry, across every chat - each one labeled
        "from <chat_name>" unless it was added in the hub itself.
      - Child group/channel: only that chat's own local entries, never
        another chat's waitlist (even though the underlying data is one
        event-wide list, this command never leaks across chats).
    Not owner-only or admin-only - matches /plan's own visibility (any
    member can check it), since seeing your position in line isn't a
    privileged action the way changing tiers/subscriptions is.

    Also dual-callable like /stats and /listusers: typed in a private DM with the bot, the group comes from the
    DM's selected hub (see hub_resolver.resolve_hub_chat_id) and the full, hub-style list is shown. A DM has no
    event of its own, so using the DM's own chat id here - as this used to - could only ever answer
    "No event found for this group".
    """
    calling_chat_id = str(update.effective_chat.id)

    if update.effective_chat.type == "private":
        hub_chat_id = await resolve_hub_chat_id(update, context, "waitlist", override_chat_id)
        if hub_chat_id is None:
            return
        is_child_caller = False
    else:
        with get_connection() as conn:
            sub_row = conn.execute(
                "SELECT owner_chat_id FROM sub_chats WHERE chat_id = ?", (calling_chat_id,),
            ).fetchone()
        is_child_caller = sub_row is not None and sub_row[0] is not None
        hub_chat_id = sub_row[0] if is_child_caller else calling_chat_id

    with get_connection() as conn:
        event_row = conn.execute(
            "SELECT event_id, waitlist_data FROM events WHERE chat_id = ? ORDER BY ROWID DESC LIMIT 1",
            (hub_chat_id,),
        ).fetchone()

    if not event_row:
        await update.message.reply_text("❌ No event found for this group\\.", parse_mode="MarkdownV2")
        return

    raw_waitlist = json.loads(event_row[1] or "[]")
    waitlist = dedupe_waitlist(raw_waitlist)
    if len(waitlist) != len(raw_waitlist):
        # Stale duplicate person-entries found (likely left over from
        # before click-time dedup existed) - persist the cleanup so they
        # don't keep resurfacing on every /waitlist call.
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE events SET waitlist_data = ? WHERE event_id = ?",
                (json.dumps(waitlist), event_row[0]),
            )
            conn.commit()

    if is_child_caller:
        count, text_lines = _render_waitlist_local(waitlist, calling_chat_id)
    else:
        count, text_lines = await _render_waitlist_all(waitlist, hub_chat_id, context)

    if count == 0:
        await update.message.reply_text("The waitlist is currently empty\\.", parse_mode="MarkdownV2")
        return

    text = f"*Waitlist* \\({count}\\):\n" + text_lines
    await update.message.reply_text(text, parse_mode="MarkdownV2")


# ---------------------------------------------------------------------------
# Global text router
# ---------------------------------------------------------------------------

async def global_text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Routes all text messages: extra-player input first, then @everyone tracking."""
    if has_extra_player_prompt(update, context):
        await handle_extra_player_input(update, context)
        return
    if joinform.has_active_form(update):             # a person in a DM answering the join form (joinform.py)
        await joinform.handle_text_answer(update, context)
        return
    await track_everyone_message(update, context)
