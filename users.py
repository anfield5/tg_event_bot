"""
User management commands: /adduser, /updateuser, /listusers, /refreshusers (and /refreshusers -all).
Moved out of handlers.py in 4.14.
"""
import re
import asyncio
from telegram import Update
from telegram.ext import ContextTypes
from telegram.error import BadRequest, RetryAfter
from config import ICON_ADMIN_ONLY, ICON_CLEAN, ICON_GLOBE, ICON_STATS, ICON_WARNING, logger
from utils import _str_or_none, escape_markdown, is_real_admin, now2ddmmyy
from db import clear_pending_left, get_connection, get_pending_left, queue_left_members, track_user
from hub_resolver import resolve_hub_chat_id, register_hub_command
from subscription import require_premium
from sheets import sync_users_sheet
from event_engine import _mention_link


def parse_user_args(args: list) -> list:
    """
    Tokenises arguments, strips '@' prefixes, and splits on spaces or commas.
    """
    if not args:
        return []
    raw_string = " ".join(args)
    tokens = re.split(r'[\s,]+', raw_string)
    return [t.lstrip('@').strip() for t in tokens if t.strip()]


# ---------------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------------

@register_hub_command("updateuser")
async def updateuser(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Updates a user's status in the current chat's registry.

    Usage: /updateuser [username(s)] [-a|-active|-p|-passive]
        -a  / -active   → status becomes 'active'
        -p  / -passive  → status becomes 'passive'

    Multiple users can be specified separated by commas:
        /updateuser @anfield, 8043690847, @anreon -a
    """
    chat_id = await resolve_hub_chat_id(update, context, "updateuser", override_chat_id)
    if chat_id is None:
        return
    args    = context.args

    if len(args) < 2:
        await update.message.reply_text(
            "❌ *Syntax error:* `/updateuser [username\\(s\\)] [-a|-active|-p|-passive]`\\.",
            parse_mode="MarkdownV2",
        )
        return

    # The last argument is the flag, everything before it is usernames
    flag = args[-1].lower().strip()
    usernames = parse_user_args(args[:-1])

    active_flags  = {"-a", "-active"}
    passive_flags = {"-p", "-passive"}

    if flag in active_flags:
        status = "active"
    elif flag in passive_flags:
        status = "passive"
    else:
        await update.message.reply_text(
            "❌ *Validation error:* Use `-a`/`-active` or `-p`/`-passive`\\.",
            parse_mode="MarkdownV2",
        )
        return

    updated = []
    unresolved = []
    with get_connection() as conn:
        cursor = conn.cursor()
        admins_cache = None
        for username in usernames:
            cursor.execute(
                "SELECT user_id FROM main_group_users WHERE chat_id = ? AND username = ?",
                (chat_id, username),
            )
            existing = cursor.fetchone()
            already_has_id = existing and existing[0] and str(existing[0]).lstrip("-").isdigit()

            if already_has_id:
                track_user(chat_id, username, status, user_id=existing[0])
                updated.append(username)
            else:
                # First time this exact username is being tracked (or it
                # was tracked before without ever resolving a real
                # user_id) - try to resolve one now via the admin list,
                # same pattern /adduser uses, so /listusers can show a
                # clickable mention instead of permanently falling back
                # to plain text.
                if admins_cache is None:
                    try:
                        admins_cache = await context.bot.get_chat_administrators(chat_id)
                    except Exception:
                        admins_cache = []
                target_username = username.lstrip("@")
                match = next(
                    (a.user for a in admins_cache if a.user.username and a.user.username.lower() == target_username.lower()),
                    None,
                )
                if match:
                    track_user(
                        chat_id, username, status, user_id=str(match.id),
                        first_name=match.first_name, last_name=match.last_name,
                    )
                    updated.append(username)
                else:
                    # No resolvable user_id at all - nothing is persisted
                    # (track_user is a no-op without one), so this person
                    # is deliberately NOT added to `updated` below, or the
                    # success message would falsely claim their status was
                    # changed when nothing was actually written.
                    unresolved.append(username)

    if not updated and unresolved:
        mentions = ", ".join(f"@{escape_markdown(u)}" for u in unresolved)
        await update.message.reply_text(
            f"{ICON_WARNING} Could not resolve a user\\_id for: {mentions} \\- nothing was updated\\. "
            f"They need to be an admin of this chat, or have already interacted with the bot at least once\\.",
            parse_mode="MarkdownV2",
        )
        return

    if len(updated) == 1:
        await update.message.reply_text(
            f"⚙️ Status for @{escape_markdown(updated[0])} updated to `{status}`\\.",
            parse_mode="MarkdownV2",
        )
    else:
        mentions = ", ".join(f"@{escape_markdown(u)}" for u in updated)
        await update.message.reply_text(
            f"⚙️ Status for {mentions} updated to `{status}`\\.",
            parse_mode="MarkdownV2",
        )
    if updated and unresolved:
        mentions = ", ".join(f"@{escape_markdown(u)}" for u in unresolved)
        await update.message.reply_text(
            f"{ICON_WARNING} Could not resolve a user\\_id for: {mentions} \\- their status was NOT changed\\.",
            parse_mode="MarkdownV2",
        )

    if unresolved:
        unresolved_list = ", ".join(f"@{escape_markdown(u)}" for u in unresolved)
        await update.message.reply_text(
            f"⚠️ Could not resolve a real user\\_id for {unresolved_list} \\(not an admin here, and hasn't "
            f"interacted with the bot yet\\) \\- they'll show as plain text \\(not clickable\\) in /listusers "
            f"until they do\\.",
            parse_mode="MarkdownV2",
        )


@register_hub_command("listusers")
async def listusers(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Shows every tracked user for this hub, with their status (active/
    passive - see track_user()'s own docstring for exactly what flips
    this). Sorted active-first, then passive. Filterable with a prefix
    argument:
      /listusers          - everyone, header "Tracked Users (N)"
      /listusers -a[ctive]  - only active, header "Active Users (N)"
      /listusers -p[assive] - only passive, header "Passive Users (N)"
    """
    chat_id = await resolve_hub_chat_id(update, context, "listusers", override_chat_id)
    if chat_id is None:
        return

    filter_arg = context.args[0].lower() if context.args else None
    if filter_arg in ("-a", "-active"):
        status_filter = "active"
        header = "Active Users"
    elif filter_arg in ("-p", "-passive"):
        status_filter = "passive"
        header = "Passive Users"
    else:
        status_filter = None
        header = "Tracked Users"

    with get_connection() as conn:
        cursor = conn.cursor()
        if status_filter:
            cursor.execute(
                "SELECT username, status, user_id FROM main_group_users WHERE chat_id = ? AND status = ?",
                (chat_id, status_filter),
            )
        else:
            cursor.execute("SELECT username, status, user_id FROM main_group_users WHERE chat_id = ?", (chat_id,))
        rows = cursor.fetchall()

    if not rows:
        await update.message.reply_text(
            f"{ICON_STATS} No users tracked for this chat\\.", parse_mode="MarkdownV2"
        )
        return

    # active first, then passive - status is otherwise stable-sorted
    # (preserves the DB's own row order within each group)
    rows.sort(key=lambda r: 0 if r[1] == "active" else 1)

    lines = [f"• {_mention_link(chat_id, r[0], r[2])} \\(`{escape_markdown(r[1])}`\\)" for r in rows]
    text = f"{ICON_STATS} *{header} \\({len(rows)}\\):*\n\n" + "\n".join(lines)
    await update.message.reply_text(text, parse_mode="MarkdownV2")


@register_hub_command("adduser")
async def adduser(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Manually adds users to the tracked user list (/listusers).
    Usage: /adduser <user_id|username> [user_id|username ...] [--chat_id chat_id | --monitor name]

    --chat_id / --monitor are how this feeds a monitored child group or
    channel's entry in main_group_users (there's no other way to populate
    it for a chat the bot doesn't otherwise see button clicks/messages in -
    see /refreshusers -all, which reads exactly these rows per monitor
    chat_id to sync the Google Sheets Users tab for that place).
    --monitor is just a friendlier alternative to --chat_id: it resolves a
    chat_name already registered via /monitor add instead of requiring the
    admin to look up and paste the raw numeric chat_id.

    Examples:
      /adduser 123456789
      /adduser username1 username2
      /adduser 123456789 --chat_id -1001234567890
      /adduser username1 username2 --monitor "Downtown Channel"
    """
    args = context.args
    if len(args) < 1:
        await update.message.reply_text(
            "❌ *Syntax error:* `/adduser <user_id|username> [user_id|username ...] [--chat_id chat_id | --monitor name]`\n\n"
            "Examples:\n"
            "  `/adduser 123456789`\n"
            "  `/adduser username1 username2`\n"
            "  `/adduser 123456789 --chat_id -1001234567890`\n"
            "  `/adduser username1 username2 --monitor \"Downtown Channel\"`",
            parse_mode="MarkdownV2",
        )
        return

    chat_id = await resolve_hub_chat_id(update, context, "adduser", override_chat_id)
    if chat_id is None:
        return

    # Only admins can use this command
    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /adduser\\.", parse_mode="MarkdownV2")
        return

    # Parse --chat_id / --monitor parameter
    target_chat_id = chat_id
    user_identifiers = []
    i = 0
    while i < len(args):
        if args[i] == "--chat_id" and i + 1 < len(args):
            target_chat_id = args[i + 1]
            i += 2
        elif args[i] == "--monitor" and i + 1 < len(args):
            monitor_name = args[i + 1]
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT chat_id FROM sub_chats WHERE chat_name = ? AND is_monitored = 1 "
                    "AND (owner_chat_id = ? OR owner_chat_id IS NULL)",
                    (monitor_name, chat_id),
                )
                monitor_row = cursor.fetchone()
            if not monitor_row:
                await update.message.reply_text(
                    f"❌ No monitor named `{escape_markdown(monitor_name)}` found\\. Check `/monitor list`\\.",
                    parse_mode="MarkdownV2",
                )
                return
            target_chat_id = monitor_row[0]
            i += 2
        else:
            # Strip a trailing comma - "/adduser 123, 456" (comma glued to
            # the first number, no space before it) would otherwise leave
            # "123," as the literal identifier, which fails the numeric
            # check entirely (a comma isn't a digit) and gets silently
            # misclassified as a username instead of the number it is.
            user_identifiers.append(args[i].rstrip(","))
            i += 1

    added = []
    already_tracked = []
    failed = []

    for identifier in user_identifiers:
        try:
            # Check if identifier is a numeric user_id
            if identifier.lstrip("-").isdigit():
                if identifier.startswith("-"):
                    # Telegram user ids are NEVER negative - only chat ids
                    # (groups/channels) are. A negative "user_id" here is
                    # almost always a copy-paste mix-up with a chat_id, and
                    # silently passing it to Telegram's API just produces a
                    # confusing generic rejection instead of this specific,
                    # actionable explanation.
                    failed.append(
                        f"{identifier}: Telegram user IDs are never negative "
                        f"\\(only group/channel chat IDs are\\) \\- did you mean `{identifier.lstrip('-')}`\\?"
                    )
                    continue
                target_user_id = identifier
                try:
                    member = await context.bot.get_chat_member(target_chat_id, int(target_user_id))
                    if member.status in ("left", "kicked"):
                        # getChatMember succeeding with status=left/kicked is a
                        # VALID response (Telegram remembers a former member),
                        # not an exception - must be checked explicitly, or
                        # anyone who ever passed through the chat (or never
                        # was in it at all, depending on visibility settings)
                        # gets silently tracked as a current active member.
                        failed.append(f"{identifier}: not currently in that chat (status={member.status})")
                    else:
                        username = member.user.username or member.user.first_name or f"user{target_user_id}"
                        with get_connection() as conn:
                            already = conn.execute(
                                "SELECT 1 FROM main_group_users WHERE chat_id = ? AND user_id = ?",
                                (target_chat_id, target_user_id),
                            ).fetchone() is not None
                        track_user(
                            target_chat_id, username, "active", user_id=target_user_id,
                            first_name=member.user.first_name, last_name=member.user.last_name,
                        )
                        if already:
                            already_tracked.append(f"@{escape_markdown(username)} \\({target_user_id}\\)")
                        else:
                            added.append(f"@{escape_markdown(username)} \\({target_user_id}\\)")
                except Exception as e:
                    # If can't get user from Telegram, fail - don't add without real user_id
                    if "Participant_id_invalid" in str(e):
                        failed.append(
                            f"{identifier}: not a valid user\\_id for this chat \\(Telegram rejected it\\)\\. "
                            f"Ask them to DM the bot with /userid to get their correct numeric ID\\."
                        )
                    else:
                        failed.append(f"{identifier}: {e}")
            else:
                # Treat as username. The Bot API's getChatMember only accepts
                # a numeric user_id - there is no way to look up a chat
                # member by @username directly. The only Bot-API-supported
                # path to resolve a username we've never seen before is the
                # chat's administrator list (getChatAdministrators returns
                # full User objects, username included) - a regular,
                # non-admin member can only be resolved once they've
                # interacted with the bot at least once (which then already
                # stores their user_id, making this whole branch moot for
                # them - see /refreshusers, ChatMemberHandler in main.py).
                target_username = identifier.lstrip("@")
                try:
                    admins = await context.bot.get_chat_administrators(target_chat_id)
                    match = next(
                        (a.user for a in admins if a.user.username and a.user.username.lower() == target_username.lower()),
                        None,
                    )
                    if match is None:
                        failed.append(
                            f"{identifier}: can't resolve a username to a user_id unless they're an "
                            f"admin of that chat or have already interacted with the bot"
                        )
                    else:
                        resolved_user_id = str(match.id)
                        resolved_username = match.username or match.first_name or target_username
                        with get_connection() as conn:
                            already = conn.execute(
                                "SELECT 1 FROM main_group_users WHERE chat_id = ? AND user_id = ?",
                                (target_chat_id, resolved_user_id),
                            ).fetchone() is not None
                        track_user(
                            target_chat_id, resolved_username, "active", user_id=resolved_user_id,
                            first_name=match.first_name, last_name=match.last_name,
                        )
                        if already:
                            already_tracked.append(f"@{escape_markdown(resolved_username)} \\({resolved_user_id}\\)")
                        else:
                            added.append(f"@{escape_markdown(resolved_username)} \\({resolved_user_id}\\)")
                except Exception as e:
                    # If can't resolve, fail - don't add without real user_id
                    failed.append(f"{identifier}: {e}")
        except Exception as e:
            failed.append(f"{escape_markdown(identifier)}: {escape_markdown(str(e))}")

    lines = []
    if target_chat_id != chat_id:
        lines.append(f"🎯 Target chat: `{target_chat_id}`")
    if added:
        lines.append(f"✅ Added: {', '.join(added)}")
    if already_tracked:
        lines.append(f"ℹ️ Already in group: {', '.join(already_tracked)}")
    if failed:
        lines.append(f"❌ Failed: {', '.join(failed)}")
    if not lines:
        lines.append("❌ No users were added\\.")

    await update.message.reply_text("\n".join(lines))




# ---------------------------------------------------------------------------
# Subscription (owner-controlled, manual payment confirmation)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Subscription (moved to subscription.py)
# ---------------------------------------------------------------------------


@register_hub_command("refreshusers")
async def refreshusers(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Synchronizes the tracked user list (the one /listusers shows) with actual
    chat membership, for THIS group only:
      - Removes (deletes) tracked users who are confirmed to have left/been
        kicked from the group, don't exist as Telegram users anymore, or are
        otherwise stale/unresolvable records.
      - Adds any chat administrator who isn't tracked yet, with status
        'active' by default.
      - Removes tracked users with no stored user_id outright (there's no
        reliable way to verify their membership without one - see the note
        below), instead of leaving them around forever.
      - Syncs the Google Sheets "Users" tab for this group (no-op on the
        free tier, since sheets are premium-only).

    To sync ALL monitored groups/channels in one go instead of just this
    one, use /refreshusers -all [-d].

    On the "adding missing members" side: the Telegram Bot API has no
    endpoint that lists every regular member of a group (only admins, via
    getChatAdministrators, which is what powers the "add" step below). Rank-
    and-file members who aren't admins get picked up automatically instead -
    either the moment they join (ChatMemberHandler in main.py) or the first
    time they click a button/send a message - not retroactively by this
    command alone. Users without a stored user_id yet (i.e. who joined
    before that tracking existed and have never interacted) get removed
    outright by this command, since getChatMember requires a numeric
    user_id, not a @username, so there's no way to ever confirm they're
    still here.
    """
    # /refreshusers -all [-d]: this group PLUS every monitored chat under it (refresh_all_chats below).
    given = list(context.args or [])
    if any(a.lower() == "-all" for a in given):
        # Resolve the group BEFORE touching the arguments: a DM picker remembers them and replays the command with
        # them, so "-all" must still be there when the replay arrives.
        chat_id = await resolve_hub_chat_id(update, context, "refreshusers", override_chat_id)
        if chat_id is None:
            return
        context.args = [a for a in given if a.lower() != "-all"]
        await refresh_all_chats(update, context, chat_id)
        return
    if given:
        await update.message.reply_text(
            f"{ICON_WARNING} Unknown option: {escape_markdown(given[0])}\nUse /refreshusers for this group or "
            f"/refreshusers \\-all \\[\\-d\\] to include every monitored chat\\.",
            parse_mode="MarkdownV2",
        )
        return

    chat_id = await resolve_hub_chat_id(update, context, "refreshusers", override_chat_id)
    if chat_id is None:
        return

    # Only admins may run this
    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /refreshusers\\.", parse_mode="MarkdownV2")
        return

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT username, user_id, status FROM main_group_users WHERE chat_id = ?", (chat_id,)
        )
        rows = cursor.fetchall()

        # Fetched once up front - reused both for resolving unresolved
        # entries below (giving a stale username-only row a real chance
        # at healing instead of unconditional removal) and for "add
        # missing admins" further down, avoiding a duplicate API call.
        try:
            admins = await context.bot.get_chat_administrators(chat_id)
        except Exception as e:
            logger.error(f"refreshusers: could not fetch admin list: {e}")
            admins = []

        # ── 1. Remove confirmed-departed/invalid/unverifiable users ──────────
        removed        = []  # user_ids confirmed departed - NOT usernames, see DELETE below
        left_info      = []  # (user_id, name, first, last) of the same people, to record them in the Sheet
        still_present  = []  # (user_id, LIVE username straight from Telegram) - verified currently in the chat
        current_admin_ids = {str(a.user.id) for a in admins}

        for username, user_id, status in rows:
            try:
                m = await context.bot.get_chat_member(
                    chat_id=int(chat_id), user_id=int(user_id)
                )
                if m.status in ["left", "kicked"] and str(user_id) not in current_admin_ids:
                    removed.append(user_id)
                    left_info.append((user_id,
                                      _str_or_none(getattr(m.user, "username", None))
                                      or _str_or_none(getattr(m.user, "first_name", None)) or username,
                                      _str_or_none(getattr(m.user, "first_name", None)),
                                      _str_or_none(getattr(m.user, "last_name", None))))
                elif m.status in ["left", "kicked"]:
                    # get_chat_member disagrees with the admin list we just
                    # fetched - this happens for anonymous admins (Remain
                    # Anonymous), where get_chat_member can incorrectly
                    # report "left" even though they're still a genuine,
                    # current admin. get_chat_administrators is the more
                    # reliable source here, so it wins - keep them.
                    still_present.append((user_id, username, None, None))
                else:
                    # Use the live Telegram username (public @handle preferred),
                    # not the possibly-stale one stored locally - this is what
                    # lets the Users sheet sync actually detect a name change.
                    live_username = getattr(m.user, "username", None) or getattr(m.user, "first_name", None) or username
                    still_present.append((user_id, live_username, m.user.first_name, m.user.last_name))
            except BadRequest as e:
                # "User not found" / "Chat member not found" - this could mean:
                # 1. User actually left the group
                # 2. User was just re-added but bot hasn't cached them yet
                # 3. Temporary API issue
                # To avoid false positives for recently re-added users, keep them
                # in the list. If they're truly gone, they'll be removed next time.
                logger.error(f"refreshusers: BadRequest for user {username} (user_id={user_id}): {e}")
                still_present.append((user_id, username, None, None))
            except Exception as e:
                # Any other error - keep them in list to avoid false removals
                logger.error(f"refreshusers: Exception for user {username} (user_id={user_id}): {e}")
                still_present.append((user_id, username, None, None))

        if removed:
            # Deletes by user_id, NOT username - a username can be reused by a
            # completely different, still-present person within the same
            # refresh cycle (they just haven't been tracked under it yet), so
            # deleting by the string alone could hit the wrong row entirely.
            cursor.executemany(
                "DELETE FROM main_group_users WHERE chat_id = ? AND user_id = ?",
                [(chat_id, uid) for uid in removed],
            )
            conn.commit()
            # They are gone from the table now - queue them until the Sheet has them (see left_pending).
            left_at = now2ddmmyy()
            queue_left_members(chat_id, [(u, n, f, l, left_at) for u, n, f, l in left_info])

        # ── 2. Add missing chat administrators as 'active' ──────────────────────
        added = []
        try:
            cursor.execute("SELECT username FROM main_group_users WHERE chat_id = ?", (chat_id,))
            already_tracked = {r[0] for r in cursor.fetchall()}

            for admin_member in admins:
                u = admin_member.user
                if u.is_bot:
                    continue
                uname = u.username or u.first_name or f"user{u.id}"
                if uname not in already_tracked:
                    track_user(chat_id, uname, "active", user_id=str(u.id),
                               first_name=u.first_name, last_name=u.last_name)
                    added.append(uname)
                still_present.append((str(u.id), uname, u.first_name, u.last_name))
        except Exception as e:
            logger.error(f"refreshusers: error while processing admin list: {e}")

    # Dedupe still_present by user_id (an admin who was already tracked
    # would otherwise appear twice - once from step 1, once from step 2).
    # Also filter out entries without valid user_id for Google Sheets sync
    still_present = list({
        str(uid): (uid, uname, first_name, last_name)
        for uid, uname, first_name, last_name in still_present if uid and uid != uname
    }.values())

    lines = []
    if removed:
        username_by_id = {uid: uname for uname, uid, _status in rows}
        mentions = ", ".join(f"@{escape_markdown(username_by_id.get(uid, uid))}" for uid in removed)
        lines.append(f"{ICON_CLEAN} Removed \\(left, invalid, or unverifiable\\): {mentions}")
    if added:
        mentions = ", ".join(f"@{escape_markdown(u)}" for u in added)
        lines.append(f"➕ Added \\(new admins found\\): {mentions}")
    if not lines:
        lines.append("✅ Nothing to change \\- list already matches the group\\.")

    # ── 2b. Surface unresolvable "Add Extra Member" entries ─────────────────
    # Someone added via Verification Mode -> Add Extra Member with no
    # resolvable real Telegram user_id gets their username used as a
    # fallback identifying key instead (see handle_extra_player_input) -
    # they can NEVER be synced to the Users sheet (every row there is keyed
    # by a real numeric USER_ID) - surfaced here so the admin knows to
    # manually resolve them, e.g. by asking the person to message the bot
    # once so a real user_id gets captured, then re-adding them.
    try:
        with get_connection() as fresh_conn:
            fresh_cursor = fresh_conn.cursor()
            fresh_cursor.execute(
                "SELECT event_id FROM events WHERE chat_id = ? AND event_status IN (0, 1) ORDER BY ROWID DESC LIMIT 1",
                (chat_id,),
            )
            active_event_row = fresh_cursor.fetchone()
            unresolved = []
            if active_event_row:
                ev_id = active_event_row[0]
                fresh_conn.commit()
                fresh_cursor.execute(
                    "SELECT username FROM event_users WHERE event_id = ? AND chat_id = ? AND status = 'going' AND user_id = username",
                    (ev_id, chat_id),
                )
                unresolved = [r[0] for r in fresh_cursor.fetchall()]
            if unresolved:
                mentions = ", ".join(f"@{escape_markdown(u)}" for u in unresolved)
                lines.append(
                    f"{ICON_WARNING} Added via Extra Member but never resolved to a real user\\_id "
                    f"\\(can't sync to Sheets without one\\): {mentions}\\. Ask them to message the bot once, then re\\-add\\."
                )
    except Exception as e:
        logger.error(f"refreshusers: unresolved-extra-member check failed: {e}")

    # ── 3. Sync the Google Sheets "Users" tab too (no-op on free tier) ──────
    try:
        pending_left = get_pending_left(chat_id)
        synced = await sync_users_sheet(chat_id, still_present, left_members=pending_left)
        if synced is not False:
            clear_pending_left(chat_id, [p[0] for p in pending_left])
        if synced is False:
            lines.append(f"{ICON_WARNING} Users tab sync incomplete \\(see logs\\) \\- it will be retried on the next refresh\\.")
        else:
            lines.append(f"{ICON_STATS} Users tab in Google Sheets synced\\.")
    except Exception as e:
        logger.error(f"refreshusers: Users sheet sync failed: {e}")
        lines.append(f"{ICON_WARNING} Could not sync the Users tab in Google Sheets\\.")

    await update.message.reply_text("\n".join(lines), parse_mode="MarkdownV2")


async def refresh_all_chats(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """
    Covers the group/channel this command was run in PLUS every monitored
    child under it (see /monitor add) - the hub's own members aren't a
    separate step, this replaces needing a plain /refreshusers call for
    the hub itself. This is a heavier, potentially slow bulk operation -
    it makes live Telegram API calls for every tracked user AND every
    admin in EVERY chat it touches, one after another - so it sits behind the explicit
    -all flag of the lightweight, everyday /refreshusers.
    """
    chat_id = await resolve_hub_chat_id(update, context, "refreshusers", override_chat_id)
    if chat_id is None:
        return

    if not await is_real_admin(context.bot, chat_id, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /refreshusers\\.", parse_mode="MarkdownV2")
        return

    if not await require_premium(update, "Monitoring sync (/refreshusers -all, tied to /monitor add)", chat_id=chat_id):
        return

    # /refreshusers -all [-d | -detailed]: with it every chat is reported as "Chatname: joined N, left M".
    options = [a.lower() for a in (context.args or [])]
    unknown = [a for a in options if a not in ("-d", "-detailed")]
    if unknown:
        await update.message.reply_text(
            f"{ICON_WARNING} Unknown option: {escape_markdown(unknown[0])}\nUse /refreshusers \\-all or "
            f"/refreshusers \\-all \\-d \\(\\-detailed\\) for a joined / left count per chat\\.",
            parse_mode="MarkdownV2",
        )
        return
    detailed = bool(options)

    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT chat_id, chat_type, chat_name FROM sub_chats WHERE is_monitored = 1 AND (owner_chat_id = ? OR owner_chat_id IS NULL)",
            (chat_id,),
        )
        monitors = cursor.fetchall()

    # The hub itself is always included too - /refreshusers -all covers the
    # group the command was run in PLUS every monitored child under it,
    # not just the children. Resolved via a live API call so this works
    # the same whether called directly from the hub or via a DM override.
    # The middle tuple field (chat_type) is never actually read anywhere
    # in the loop below - it's only there so this entry has the same
    # shape as the sub_chats query result above it gets prepended to.
    try:
        hub_chat_obj = await context.bot.get_chat(int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id)
        hub_chat_name = hub_chat_obj.title or chat_id
    except Exception:
        hub_chat_name = chat_id
    monitors = [(chat_id, None, hub_chat_name)] + list(monitors)

    total_chats = len(monitors)
    progress_msg = None
    try:
        progress_msg = await update.message.reply_text(
            f"{ICON_GLOBE} Refreshing 0/{total_chats} chats\\.\\.\\.", parse_mode="MarkdownV2"
        )
    except Exception as e:
        logger.error(f"refreshusers -all: could not send progress message: {e}")

    lines = [f"{ICON_GLOBE} *Processing monitored groups/channels:*"]
    total_joined = total_left = 0
    for processed_count, (monitor_chat_id, chat_type, chat_name) in enumerate(monitors, start=1):
        try:
            with get_connection() as conn_mon:
                cursor_mon = conn_mon.cursor()

                # Fetched once up front - reused both for cross-checking a
                # "left"/"kicked" get_chat_member result below (Telegram's
                # own get_chat_member can incorrectly report an anonymous
                # admin as departed - the admin list is the more reliable
                # source for them) and for "add missing admins" further
                # down, avoiding a duplicate API call.
                try:
                    monitor_admins = await context.bot.get_chat_administrators(int(monitor_chat_id))
                except Exception as e:
                    logger.error(f"refreshusers -all: could not fetch admins for {chat_name}: {e}")
                    monitor_admins = []
                current_monitor_admin_ids = {str(a.user.id) for a in monitor_admins}

                # Local sync for monitored group (remove departed, add admins)
                cursor_mon.execute(
                    "SELECT username, user_id, status FROM main_group_users WHERE chat_id = ?",
                    (monitor_chat_id,),
                )
                monitor_rows = cursor_mon.fetchall()

                monitor_removed = []  # user_ids confirmed departed - NOT usernames
                monitor_left_info = []  # (user_id, name, first, last) of the same people
                monitor_present = []

                for username, user_id, status in monitor_rows:
                    try:
                        m = await context.bot.get_chat_member(
                            chat_id=int(monitor_chat_id), user_id=int(user_id)
                        )
                        if m.status in ["left", "kicked"] and str(user_id) not in current_monitor_admin_ids:
                            monitor_removed.append(user_id)
                            monitor_left_info.append((user_id,
                                                      _str_or_none(getattr(m.user, "username", None))
                                                      or _str_or_none(getattr(m.user, "first_name", None)) or username,
                                                      _str_or_none(getattr(m.user, "first_name", None)),
                                                      _str_or_none(getattr(m.user, "last_name", None))))
                        elif m.status in ["left", "kicked"]:
                            # Disagrees with the admin list just fetched -
                            # trust that over get_chat_member for the same
                            # anonymous-admin reason as /refreshusers.
                            monitor_present.append((user_id, username, None, None))
                        else:
                            live_username = getattr(m.user, "username", None) or getattr(m.user, "first_name", None) or username
                            monitor_present.append((user_id, live_username, m.user.first_name, m.user.last_name))
                    except BadRequest as e:
                        # Same protective handling as /refreshusers' own loop -
                        # a transient API error is NOT confirmation of
                        # departure, keep them rather than risk a false removal.
                        logger.error(f"refreshusers -all: BadRequest for user {username} (user_id={user_id}) in {monitor_chat_id}: {e}")
                        monitor_present.append((user_id, username, None, None))
                    except Exception as e:
                        logger.error(f"refreshusers -all: Exception for user {username} (user_id={user_id}) in {monitor_chat_id}: {e}")
                        monitor_present.append((user_id, username, None, None))

                if monitor_removed:
                    # Deletes by user_id, NOT username - see /refreshusers'
                    # own fix for the full reused-username reasoning.
                    cursor_mon.executemany(
                        "DELETE FROM main_group_users WHERE chat_id = ? AND user_id = ?",
                        [(monitor_chat_id, uid) for uid in monitor_removed],
                    )
                    conn_mon.commit()
                    monitor_left_at = now2ddmmyy()
                    queue_left_members(monitor_chat_id,
                                       [(u, n, f, l, monitor_left_at) for u, n, f, l in monitor_left_info])

                # Add missing admins for monitored group - reuses
                # monitor_admins fetched above, no second API call.
                monitor_added = []
                try:
                    cursor_mon.execute("SELECT username FROM main_group_users WHERE chat_id = ?", (monitor_chat_id,))
                    monitor_tracked = {r[0] for r in cursor_mon.fetchall()}

                    for admin_member in monitor_admins:
                        u = admin_member.user
                        if u.is_bot:
                            continue
                        uname = u.username or u.first_name or f"user{u.id}"
                        if uname not in monitor_tracked:
                            track_user(monitor_chat_id, uname, "active", user_id=str(u.id),
                                       first_name=u.first_name, last_name=u.last_name)
                            monitor_added.append(uname)
                        monitor_present.append((str(u.id), uname, u.first_name, u.last_name))
                except Exception as e:
                    logger.error(f"refreshusers -all: could not process admins for {chat_name}: {e}")

            # Dedupe monitor_present
            monitor_present = list({
                str(uid): (uid, uname, first_name, last_name)
                for uid, uname, first_name, last_name in monitor_present
            }.values())

            # Sync to sheets with chat_id (each monitor gets its own chat_id)
            pending_left = get_pending_left(monitor_chat_id)
            sync_stats = {}
            synced = await sync_users_sheet(monitor_chat_id, monitor_present, sheet_owner_chat_id=chat_id,
                                            left_members=pending_left, **({"stats": sync_stats} if detailed else {}))
            if synced is not False:
                clear_pending_left(monitor_chat_id, [p[0] for p in pending_left])

            if detailed:
                # What the Users tab really got this time; a hub with no sheet has no such count, so what this refresh
                # itself found (the departed, the admins it added) is shown instead.
                if sync_stats:
                    joined, left = sync_stats["joined"], sync_stats["left"]
                else:
                    joined, left = len(monitor_added), len(monitor_removed)
                total_joined += joined
                total_left += left
                counts = f"joined {joined}, left {left}"
                if synced is False:
                    status_line = f"  ⚠️ {escape_markdown(chat_name)}: {counts} \\(Users tab incomplete, will retry\\)"
                else:
                    status_line = f"  ✅ {escape_markdown(chat_name)}: {counts}"
            else:
                if synced is False:
                    status_line = f"  ⚠️ Partly synced \\(Users tab incomplete, will retry\\): `{escape_markdown(chat_name)}`"
                else:
                    status_line = f"  ✅ Synced: `{escape_markdown(chat_name)}`"
                if monitor_removed:
                    status_line += f" \\(-{len(monitor_removed)}\\)"
                if monitor_added:
                    status_line += f" \\(+{len(monitor_added)}\\)"
            lines.append(status_line)
        except Exception as e:
            logger.error(f"refreshusers -all failed for {chat_name}: {e}")
            error_summary = str(e)[:80]
            lines.append(f"  ❌ Failed: `{escape_markdown(chat_name)}` \\- {escape_markdown(error_summary)}")

        if progress_msg is not None:
            try:
                await progress_msg.edit_text(
                    f"{ICON_GLOBE} Refreshing {processed_count}/{total_chats} chats\\.\\.\\.",
                    parse_mode="MarkdownV2",
                )
            except Exception:
                # Rate limit, message deleted by the admin, or the text
                # happened to be identical to the last edit ("message is
                # not modified") - none of these should ever interrupt
                # the actual sync work still in progress.
                pass

    if progress_msg is not None:
        try:
            await progress_msg.delete()
        except Exception:
            pass

    if detailed:
        lines.append(f"*Total:* joined {total_joined}, left {total_left}")
    await _send_report(update, lines)


async def _send_report(update, lines, limit: int = 3800, attempts: int = 3):
    """
    Sends a multi-line MarkdownV2 report so that it ALWAYS arrives, even though the work that produced it may have
    taken minutes (one Telegram call per tracked user per chat): split into messages under Telegram's 4096-character
    cap, a flood wait or a timeout is retried, and a text Telegram cannot parse is sent again as plain text. Without
    this a single failed reply_text lost the whole report after all the syncing was done.
    """
    chunks, current = [], ""
    for line in lines:
        if current and len(current) + 1 + len(line) > limit:
            chunks.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)

    for chunk in chunks:
        sent = False
        for attempt in range(attempts):
            try:
                await update.message.reply_text(chunk, parse_mode="MarkdownV2")
                sent = True
                break
            except RetryAfter as e:
                await asyncio.sleep(min(float(getattr(e, "retry_after", 1) or 1), 30))
            except BadRequest as e:
                logger.error(f"report: MarkdownV2 refused ({e}), sending as plain text")
                break
            except Exception as e:
                logger.error(f"report: send failed on attempt {attempt + 1}/{attempts}: {e}")
                await asyncio.sleep(1)
        if sent:
            continue
        plain = re.sub(r"\\(.)", r"\1", chunk).replace("*", "").replace("`", "")
        try:
            await update.message.reply_text(plain)
        except Exception as e:
            logger.error(f"report: could not be delivered at all: {e}")
