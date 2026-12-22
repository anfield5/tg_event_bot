from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    ApplicationHandlerStop,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ChatMemberHandler,
    filters,
)
from telegram.request import HTTPXRequest
from actions_log import run_flusher as run_actions_flusher
from config import TELEGRAM_TOKEN, TELEGRAM_PROXY, BOT_VERSION, CONTROL_SHEET_ID, OWNER_USER_IDS, logger
from db import init_db, track_user, register_chat_added, register_chat_removed, update_chat_role, log_command_usage, is_bot_locked, prune_command_log, COMMAND_LOG_RETENTION_DAYS
from utils import get_admin_contact
from hub_resolver import hub_pick_callback_handler, start_command, switchgroup_command
from handlers import (
    help_command, help_callback_handler, help_back_handler, upgrade_info_callback_handler, userid, chatid,
    newevent, deleteevent, deleteevent_callback_handler, editevent,
    notify,
    shareevent, waitlist_command,
    alias_command,
    monitor_command,
    button_handler,
    global_text_router,
)
from users import updateuser, listusers, refreshusers, adduser
from stats import (
    stats_command,
    stats_users_callback_handler,
    stats_distribution_callback_handler,
    stats_back_callback_handler,
)
from subscription import (
    setsheet, plan_command,
    _push_control_sheet_main, _push_control_sheet_channels,
    _push_control_sheet_chats_log,
)
from owner import (
    setsub, allgroups_command, allchannels_command, allgroups_page_callback_handler, allchannels_page_callback_handler,
    updatefeature, lockbot, version_command, showtable, _push_control_sheet_botconfig,
)
from utils import now2ddmmyy
from who import who_command
from reopen import reopen_command, reopen_callback_handler
from events_overview import events_command
from forgetuser import forgetuser_command, forgetuser_callback_handler
from settings_view import settings_command
from hideability import hideability_command
import asyncio
import joinform
import geminimodel


async def lock_gate(update, context):
    """
    Runs before every single command and button click, in every chat -
    registered at group=-3, earlier than track_command_interaction/
    log_command_usage_handler below, so a locked bot doesn't even track
    or log interactions from non-owners while locked.

    When /lockbot on is active, stops all further processing (via
    ApplicationHandlerStop) for anyone not in OWNER_USER_IDS - but,
    unlike earlier, now actually tells them why: a command gets a
    reply with a button to message the bot owner directly; a button
    click gets a show_alert popup with the same contact info as plain
    text (Telegram alerts can't contain clickable links). Both use the
    same get_admin_contact() the premium-upgrade flow already uses, so
    there's one place to update this contact info, not two copies
    quietly drifting apart. Owners themselves are completely
    unaffected: every command and button (including /lockbot off
    itself) keeps working normally for them regardless of lock state.
    """
    if not is_bot_locked():
        return
    user = update.effective_user
    if user is not None and user.id in OWNER_USER_IDS:
        return

    # Exemption: voting on an event an owner already posted still works
    # for everyone while locked - Going/Not Going/ADD/Drop/ALL. Every
    # OTHER callback (admin-only verification actions, Add Extra
    # Member, help/upgrade_info buttons) and every command remain
    # blocked below.
    VOTING_PREFIXES = ("going_", "notgoing_", "add_", "sub_", "dropall_")
    if update.callback_query is not None and update.callback_query.data is not None:
        if update.callback_query.data.startswith(VOTING_PREFIXES):
            return

    contact_label, contact_url = get_admin_contact()
    if update.callback_query is not None:
        try:
            await update.callback_query.answer(
                f"🔒 This bot is currently locked. For questions: {contact_url}",
                show_alert=True,
            )
        except Exception:
            pass
    elif update.message is not None:
        try:
            await update.message.reply_text(
                "🔒 This bot is currently locked and unavailable\\.",
                parse_mode="MarkdownV2",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(contact_label, url=contact_url)]]),
            )
        except Exception:
            pass
    raise ApplicationHandlerStop


async def track_command_interaction(update, context):
    """
    Fires before every /command in every group chat (registered in an
    earlier handler group in main() below, so it runs alongside - not
    instead of - the actual command's own handler). Marks the invoking
    user as tracked, the same way a Going/Not Going click already does.

    The point: previously, purely informational commands like /help never
    left any trace in hub_users at all - only actual event
    interactions or /refreshusers did. That made older groups (added
    before all_groups existed) invisible for the DM hub-resolution
    backfill unless someone happened to click an event button. Now ANY
    command run inside a group is enough to register it.

    Skipped entirely for DMs (private chats aren't "groups" to track
    membership for) and for bot senders (channel posts forwarded through
    a linked discussion group show up as sent by a bot account).
    """
    chat = update.effective_chat
    if chat is None or chat.type == "private":
        return
    user = update.effective_user
    if user is None or user.is_bot:
        return

    username = user.username or user.first_name or f"user{user.id}"
    track_user(
        str(chat.id), username, "active",
        user_id=str(user.id), first_name=user.first_name, last_name=user.last_name,
    )


async def log_command_usage_handler(update, context):
    """
    Fires before every /command in EVERY chat, including DMs (unlike
    track_command_interaction above, which only cares about group
    presence - this is about usage statistics generally, and a DM command
    is still a real use of the bot). Registered in the same early handler
    group, so it runs alongside - not instead of - the actual command's
    own handler.

    Records both the parsed command name (e.g. "newevent") and the full
    raw text as typed (e.g. "/newevent Friday Football -date 25.12.2026")
    via command_text - the parsed name is what you'd group/count by, the
    raw text is what you'd want if you ever need to see exactly what
    someone typed.
    """
    chat = update.effective_chat
    message = update.effective_message
    user = update.effective_user
    if chat is None or message is None or not message.text:
        return
    if user is None or user.is_bot:
        return

    command = message.text.split()[0].lstrip("/").split("@")[0]
    log_command_usage(str(chat.id), user.id, command, message.text, now2ddmmyy())


async def on_chat_member_update(update, context):
    """
    Automatically tracks users who join the group as 'active',
    and marks users who leave/are kicked as 'passive'.
    This powers /refreshusers without requiring manual /adduser.
    Does NOT write to Google Sheets itself - UserPresenceLog gets updated
    later, separately, by sync_users_sheet when it next runs and notices
    the MEMBER -> LEFT transition (see sheets.py).
    """
    result = update.chat_member
    if not result:
        return

    chat_id    = str(result.chat.id)
    new_member = result.new_chat_member
    user       = new_member.user

    if new_member.status in ["member", "administrator", "creator", "restricted"]:
        # User joined or was added
        username = user.username or user.first_name or f"user{user.id}"
        track_user(chat_id, username, "active", user_id=str(user.id),
                   first_name=user.first_name, last_name=user.last_name)
        logger.info(f"Auto-tracked new member @{username} in chat {chat_id}")

    elif new_member.status in ["left", "kicked"]:
        # User left or was removed
        username = user.username or user.first_name or f"user{user.id}"
        track_user(chat_id, username, "passive", user_id=str(user.id),
                   first_name=user.first_name, last_name=user.last_name)
        logger.info(f"Marked @{username} as passive (left/kicked) in chat {chat_id}")
        # UserPresenceLog will be updated by sync_users_sheet when status changes to LEFT


async def _on_startup(application):
    """Runs once after the bot initializes: starts the writer of the Actions tab (actions_log.py), then syncs the Control Sheet."""
    application.create_task(run_actions_flusher())
    application.create_task(_run_daily_maintenance())
    await _sync_control_sheet_on_startup(application)


async def _run_daily_maintenance():
    """Once at start and then every 24 h: drops command_log rows older than the retention."""
    while True:
        try:
            removed = await asyncio.to_thread(prune_command_log)
            if removed:
                logger.info(f"command_log: {removed} row(s) older than {COMMAND_LOG_RETENTION_DAYS} days removed")
        except Exception as e:
            logger.error(f"command_log cleanup failed: {e}")
        await asyncio.sleep(24 * 3600)


async def _sync_control_sheet_on_startup(application):
    """
    Runs once after the bot finishes initializing. If CONTROL_SHEET_ID is
    configured, pushes the current all_groups + all_channels + feature
    matrix to the Control Sheet right away - otherwise the sheet would stay
    empty until the first /setsub call.
    """
    if not CONTROL_SHEET_ID:
        return
    groups_ok    = await _push_control_sheet_main()
    channels_ok  = await _push_control_sheet_channels()
    subconfig_ok = await _push_control_sheet_botconfig()
    chats_log_ok = await _push_control_sheet_chats_log()
    if groups_ok and channels_ok and subconfig_ok and chats_log_ok:
        logger.info("Control Sheet synced at startup (GROUPS + CHANNELS + BOTCONFIG + chats_log).")
    else:
        logger.error(
            f"Control Sheet startup sync incomplete - GROUPS: {'ok' if groups_ok else 'FAILED'}, "
            f"CHANNELS: {'ok' if channels_ok else 'FAILED'}, "
            f"BOTCONFIG: {'ok' if subconfig_ok else 'FAILED'}, "
            f"chats_log: {'ok' if chats_log_ok else 'FAILED'}. Check CONTROL_SHEET_ID, sharing "
            f"permissions, and that all four tabs exist with the exact names 'GROUPS', 'CHANNELS', 'BOTCONFIG', and 'chats_log'."
        )


async def on_my_chat_member_update(update, context):
    """
    Tracks the BOT'S OWN membership changes (added to / removed from a
    group or channel, AND promoted/demoted while still present) - a
    DIFFERENT Telegram update type from regular user membership changes
    (see on_chat_member_update above, which only fires for OTHER users).
    Populates all_groups/all_channels the instant the bot joins a new
    chat (default type 'FREE' for groups), keeps their `role` column
    (MEMBER/ADMIN) in sync the instant Telegram reports a status change
    even without an add/remove, and moves that row into all_chats_bot_log
    with a removal timestamp the instant it's kicked or leaves. Also
    pushes the Control Sheet's GROUPS/CHANNELS tabs right away, so they
    never lag behind reality waiting for the next /setsub or bot restart.
    """
    result = update.my_chat_member
    if not result:
        return

    chat        = result.chat
    chat_id     = str(chat.id)
    old_status  = result.old_chat_member.status
    new_status  = result.new_chat_member.status

    was_present = old_status in ("member", "administrator", "creator", "restricted")
    is_present  = new_status in ("member", "administrator", "creator", "restricted")
    new_role    = "ADMIN" if new_status == "administrator" else "MEMBER"

    if is_present and not was_present:
        chat_name  = chat.title or chat.username or chat_id
        # A chat has a public @username iff it's discoverable/joinable by
        # anyone via that handle - the standard signal for "public" vs
        # "private" (invite-link-only) groups and channels.
        visibility = "public" if chat.username else "private"
        chat_type  = "channel" if chat.type == "channel" else "group"
        register_chat_added(chat_id, chat_name, chat_type, visibility, now2ddmmyy(), role=new_role)
        logger.info(f"Bot added to {chat_type} {chat_id} ({chat_name}, {visibility}, role={new_role})")
    elif was_present and not is_present:
        register_chat_removed(chat_id, now2ddmmyy())
        logger.info(f"Bot removed from chat {chat_id}")
    elif was_present and is_present:
        old_role = "ADMIN" if old_status == "administrator" else "MEMBER"
        if old_role == new_role:
            return  # e.g. restricted <-> member with the same MEMBER role - nothing to sync
        update_chat_role(chat_id, new_role)
        logger.info(f"Bot role changed in chat {chat_id}: {old_role} -> {new_role}")
    else:
        return  # never present before or after - nothing to sync


    if not CONTROL_SHEET_ID:
        return
    try:
        await _push_control_sheet_main()
        await _push_control_sheet_channels()
        await _push_control_sheet_chats_log()
    except Exception as e:
        logger.error(f"Control Sheet sync after bot membership change failed: {e}")


def main():
    if not TELEGRAM_TOKEN:
        logger.error("BOT_TOKEN is required in environment variables!")
        return

    init_db()

    proxy_kwargs = {}
    if TELEGRAM_PROXY:
        proxy_kwargs["proxy"] = TELEGRAM_PROXY
        logger.info("Using proxy for Telegram API requests.")

    # Two SEPARATE HTTPXRequest instances, each with its own connection
    # pool - get_updates holds one connection open for a long time (long-
    # polling waits for new updates), while every other call (sendMessage,
    # editMessageText, etc.) needs its own pool so it's never blocked
    # waiting on that long-lived connection. connection_pool_size is raised
    # above PTB's default for the general-purpose request object since this
    # bot edits several child-chat messages concurrently via asyncio.gather
    # (see update_all_shared_views) - a too-small pool here causes exactly
    # "Pool timeout: All connections in the connection pool are occupied."
    request = HTTPXRequest(
        connect_timeout=20.0, read_timeout=20.0,
        connection_pool_size=16,
        **proxy_kwargs,
    )
    get_updates_request = HTTPXRequest(
        connect_timeout=20.0, read_timeout=20.0,
        connection_pool_size=4,
        **proxy_kwargs,
    )

    app = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .request(request)
        .get_updates_request(get_updates_request)
        .post_init(_on_startup)
        .build()
    )

    # 1. Inline button callbacks - pattern-specific handlers MUST be
    # registered before the catch-all button_handler. PTB checks handlers in
    # registration order within the same group and stops at the first one
    # whose check passes; button_handler has no pattern (matches every
    # callback_query), so if it were registered first it would swallow
    # "help_*" callbacks before help_callback_handler/help_back_handler ever
    # ran - which is exactly why the /help inline buttons did nothing.
    #
    # help_back_handler ("^help_back$") must ALSO come before
    # help_callback_handler ("^help_"), since the broader "^help_" pattern
    # matches "help_back" too - registered in the other order, the Back
    # button would always fall through to help_callback_handler's "Unknown
    # section" fallback instead of returning to the main help menu.
    app.add_handler(CallbackQueryHandler(help_back_handler, pattern="^help_back$"))
    app.add_handler(CallbackQueryHandler(upgrade_info_callback_handler, pattern="^upgrade_info_"))
    app.add_handler(CallbackQueryHandler(help_callback_handler, pattern="^help_"))
    app.add_handler(CallbackQueryHandler(hub_pick_callback_handler, pattern="^(hubpick|switchpick)_"))
    app.add_handler(CallbackQueryHandler(allgroups_page_callback_handler, pattern="^allgroups"))
    app.add_handler(CallbackQueryHandler(allchannels_page_callback_handler, pattern="^allchannels_"))
    app.add_handler(CallbackQueryHandler(stats_users_callback_handler, pattern="^statsusers_"))
    app.add_handler(CallbackQueryHandler(stats_distribution_callback_handler, pattern="^statsdist_"))
    app.add_handler(CallbackQueryHandler(stats_back_callback_handler, pattern="^statsback_"))
    app.add_handler(CallbackQueryHandler(deleteevent_callback_handler, pattern="^delev(pick|yes|no)_"))
    app.add_handler(CallbackQueryHandler(reopen_callback_handler, pattern="^reopen_"))
    app.add_handler(CallbackQueryHandler(forgetuser_callback_handler, pattern="^forget(yes|no)_"))
    app.add_handler(CallbackQueryHandler(joinform.choice_callback, pattern="^jfc_"))
    app.add_handler(CallbackQueryHandler(joinform.language_callback, pattern="^jfl_"))
    app.add_handler(CallbackQueryHandler(geminimodel.geminimodel_callback, pattern="^gm_"))
    app.add_handler(CallbackQueryHandler(button_handler))

    # 2. Chat member join/leave tracking
    app.add_handler(ChatMemberHandler(on_chat_member_update, ChatMemberHandler.CHAT_MEMBER))
    app.add_handler(ChatMemberHandler(on_my_chat_member_update, ChatMemberHandler.MY_CHAT_MEMBER))
    # Runs in an earlier group (-1) so it fires alongside every command's
    # own handler (registered in the default group 0 below), not instead
    # of it - marks the invoker as tracked for ANY command, not just
    # event-button clicks or /refreshusers (see track_command_interaction).
    app.add_handler(MessageHandler(filters.COMMAND, lock_gate), group=-3)
    app.add_handler(CallbackQueryHandler(lock_gate), group=-3)
    app.add_handler(MessageHandler(filters.COMMAND, track_command_interaction), group=-1)
    app.add_handler(MessageHandler(filters.COMMAND, log_command_usage_handler), group=-2)

    # 3. Core commands
    app.add_handler(CommandHandler("start",        start_command))
    app.add_handler(CommandHandler("switchgroup",  switchgroup_command))
    app.add_handler(CommandHandler("help",         help_command))
    app.add_handler(CommandHandler("userid",       userid))
    app.add_handler(CommandHandler("chatid",       chatid))
    app.add_handler(CommandHandler("newevent",     newevent))
    app.add_handler(CommandHandler("deleteevent",  deleteevent))
    app.add_handler(CommandHandler("editevent",    editevent))
    app.add_handler(CommandHandler("notify",       notify))
    app.add_handler(CommandHandler("updateuser",   updateuser))
    app.add_handler(CommandHandler("listusers",    listusers))
    app.add_handler(CommandHandler("refreshusers", refreshusers))
    app.add_handler(CommandHandler("adduser",      adduser))
    app.add_handler(CommandHandler("shareevent",   shareevent))
    app.add_handler(CommandHandler("waitlist",     waitlist_command))

    # 4. Alias subsystem
    app.add_handler(CommandHandler("alias", alias_command))

    # 5. Monitor subsystem
    app.add_handler(CommandHandler("monitor", monitor_command))

    # 6. Subscription control (owner-only, checked inside setsub itself)
    app.add_handler(CommandHandler("setsub", setsub))
    app.add_handler(CommandHandler("lockbot", lockbot))
    app.add_handler(CommandHandler("version", version_command))
    app.add_handler(CommandHandler("geminimodel", geminimodel.geminimodel_command))
    app.add_handler(CommandHandler("showtable", showtable))
    app.add_handler(CommandHandler("updatefeature", updatefeature))
    app.add_handler(CommandHandler("setsheet", setsheet))
    app.add_handler(CommandHandler("plan", plan_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("who", who_command))
    app.add_handler(CommandHandler("reopen", reopen_command))
    app.add_handler(CommandHandler("events", events_command))
    app.add_handler(CommandHandler("forgetuser", forgetuser_command))
    app.add_handler(CommandHandler("settings", settings_command))
    app.add_handler(CommandHandler("hideability", hideability_command))
    app.add_handler(CommandHandler("joinform", joinform.joinform_command))
    app.add_handler(CommandHandler("joinlink", joinform.joinlink_command))
    app.add_handler(CommandHandler("allgroups", allgroups_command))
    app.add_handler(CommandHandler("allchannels", allchannels_command))

    # 5. Text message router (extra player input + @everyone)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, global_text_router))

    logger.info(f"Bot v{BOT_VERSION} started. Polling...")
    logger.info(f"OWNER_USER_IDS configured: {OWNER_USER_IDS or '(empty - no owner-only commands will work)'}")
    app.run_polling(allowed_updates=["message", "callback_query", "chat_member", "my_chat_member"])


if __name__ == "__main__":
    main()
