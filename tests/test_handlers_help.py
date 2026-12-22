"""
Handler tests: /help screens, menus and what they say about each command.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── /help (tier-aware keyboard) ─────────────────────────────────────────────

class TestHelpTierAwareKeyboard:

    async def test_free_hub_shows_locked_alias_and_monitoring_buttons(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        flat = [btn for row in keyboard.inline_keyboard for btn in row]
        alias_btn   = next(b for b in flat if "Alias" in b.text)
        monitor_btn = next(b for b in flat if "Monitoring" in b.text)
        assert config.ICON_PREMIUM in alias_btn.text
        assert config.ICON_PREMIUM in monitor_btn.text
        assert alias_btn.callback_data == "upgrade_info_aliases"
        assert monitor_btn.callback_data == "upgrade_info_monitoring"

    async def test_premium_hub_shows_active_alias_and_monitoring_buttons(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        flat = [btn for row in keyboard.inline_keyboard for btn in row]
        alias_btn   = next(b for b in flat if "Alias" in b.text)
        monitor_btn = next(b for b in flat if "Monitoring" in b.text)
        assert config.ICON_PREMIUM not in alias_btn.text
        assert config.ICON_PREMIUM not in monitor_btn.text
        assert alias_btn.callback_data == "help_alias"
        assert monitor_btn.callback_data == "help_monitoring"

    async def test_row_layout_lifecycle_distribution_first_aliases_monitoring_second(self, db_path):
        """Row 1: More/Hide Flags toggle (topmost). Row 2: Users + Utility.
        Row 3: Event Lifecycle + Distribution. Row 4: Aliases + Monitoring.
        Row 5: DM Access."""
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        rows = keyboard.inline_keyboard
        assert len(rows) == 5
        assert any("MORE" in b.text for b in rows[0])
        row1_texts = [b.text for b in rows[1]]
        row2_texts = [b.text for b in rows[2]]
        assert any("Users" in t for t in row1_texts)
        assert any("Utility" in t for t in row1_texts)
        assert any("Lifecycle" in t for t in row2_texts)
        assert any("Distribution" in t for t in row2_texts)
        row3_texts = [b.text for b in rows[3]]
        assert any("Alias" in t for t in row3_texts)
        assert any("Monitoring" in t for t in row3_texts)
        row4_texts = [b.text for b in rows[4]]
        assert any("DM Access" in t for t in row4_texts)

    async def test_distribution_button_always_active(self, db_path):
        """Distribution (shareevent) is free for everyone, regardless of tier."""
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        flat = [btn for row in keyboard.inline_keyboard for btn in row]
        dist_btn = next(b for b in flat if "Distribution" in b.text)
        assert dist_btn.callback_data == "help_distribution"

    async def test_lifecycle_button_locked_on_free_hub(self, db_path):
        """Event Lifecycle bundles -limit/-reserve (event_limit, PRO by
        default) alongside newevent/editevent themselves, so a FREE hub
        sees it locked even though newevent/editevent are free on their own."""
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        flat = [btn for row in keyboard.inline_keyboard for btn in row]
        life_btn = next(b for b in flat if "Lifecycle" in b.text)
        assert life_btn.callback_data == "upgrade_info_lifecycle"
        assert config.ICON_PREMIUM in life_btn.text

class TestUpgradeInfoCallback:
    """Tapping a locked /help section button opens an upgrade-info message
    (built from all_features.description) instead of the old dead-end alert."""

    async def test_shows_feature_description_status_and_contact_button(self, db_path):
        bot = make_bot()
        chat = make_chat(chat_id=-100123)

        query = MagicMock()
        query.data = "upgrade_info_aliases"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_chat = chat
        upd.effective_user = make_user()
        ctx = make_context(bot=bot, args=[])

        await handlers.upgrade_info_callback_handler(upd, ctx)

        query.edit_message_text.assert_awaited_once()
        text = query.edit_message_text.call_args.args[0]
        assert "Aliases" in text
        assert "Currently: FREE" in text
        assert "child groups/channels" in text  # from all_features.description

        keyboard = query.edit_message_text.call_args.kwargs["reply_markup"]
        buttons = [b for row in keyboard.inline_keyboard for b in row]
        contact_btn = next(b for b in buttons if "owner" in b.text.lower())
        assert contact_btn.url == "https://t.me/anefex"
        back_btn = next(b for b in buttons if "Back" in b.text)
        assert back_btn.callback_data == "help_back"

class TestHelpOwnerFlag:
    """/help -a shows owner-only commands, but only to actual owners."""

    async def test_owner_sees_owner_commands(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), patch("help_system.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-100123)
            user = make_user(user_id=555)
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(bot=bot, args=["-o"])

            await handlers.help_command(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "Owner" in reply and "/setsub" not in reply, "the first screen is only the menu"
            kb = msg.reply_text.call_args.kwargs["reply_markup"]
            assert "/setsub" in help_system._build_owner_help_text("access")
            assert sum(len(r) for r in kb.inline_keyboard) == len(help_system.OWNER_HELP_CATEGORIES)

    async def test_non_owner_gets_regular_help(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), patch("help_system.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-100123)
            user = make_user(user_id=999)  # not the owner
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(bot=bot, args=["-o"])

            await handlers.help_command(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "Main Commands" in reply
            assert "/setsub" not in reply

class TestHelpPremiumIconsInDM:
    """
    Regression test: /help from a DM was always checking the DM chat's own
    (never-premium) id for the Aliases/Monitoring PRO gating, instead of
    whichever group is actually selected for that DM conversation - so a
    genuinely PRO group's buttons showed as locked when /help was run via
    DM. Must use the sticky-selected group (hub_resolver.py) instead.
    """

    async def test_pro_group_auto_detected_when_help_is_the_first_command(self, db_path):
        """
        The exact reported bug: /help run as the very FIRST command in a DM
        conversation, before any sticky selection exists yet, still showed
        PRO buttons as locked even though the user administers exactly one
        (genuinely PRO) group. Must auto-detect it, same as other commands.
        """
        insert_premium(db_path, chat_id="-100111")

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg = make_message(chat=dm_chat)
        upd = make_update(chat=dm_chat, message=msg)
        ctx = make_context(bot=bot, args=[])  # no selected_hub_chat_id set at all

        await handlers.help_command(upd, ctx)

        buttons = [b for row in msg.reply_text.call_args.kwargs["reply_markup"].inline_keyboard for b in row]
        alias_btn = next(b for b in buttons if "Aliases" in b.text)
        assert alias_btn.callback_data == "help_alias"
        assert "PRO" not in alias_btn.text
        assert ctx.user_data.get("selected_hub_chat_id") == "-100111"

    async def test_pro_group_selected_shows_unlocked_buttons(self, db_path):
        insert_premium(db_path, chat_id="-100111")

        bot = make_bot()
        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg = make_message(chat=dm_chat)
        upd = make_update(chat=dm_chat, message=msg)
        ctx = make_context(bot=bot, args=[])
        ctx.user_data["selected_hub_chat_id"] = "-100111"

        await handlers.help_command(upd, ctx)

        buttons = [b for row in msg.reply_text.call_args.kwargs["reply_markup"].inline_keyboard for b in row]
        alias_btn = next(b for b in buttons if "Aliases" in b.text)
        assert alias_btn.callback_data == "help_alias"
        assert "PRO" not in alias_btn.text

    async def test_in_group_free_still_shows_locked_buttons(self, db_path):
        """Unchanged behavior check: inside a free group, buttons stay locked."""
        bot = make_bot()
        chat = make_chat(chat_id=-100999, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.help_command(upd, ctx)

        buttons = [b for row in msg.reply_text.call_args.kwargs["reply_markup"].inline_keyboard for b in row]
        alias_btn = next(b for b in buttons if "Aliases" in b.text)
        assert alias_btn.callback_data == "upgrade_info_aliases"

class TestHelpCallbackAndBackHandler:
    """Previously had zero direct test coverage (only ever verified via
    one-off manual scripts during development, never added to the suite)."""

    async def test_help_callback_handler_shows_the_requested_section(self, db_path):
        chat = make_chat(chat_id=-100123)
        query = MagicMock()
        query.data = "help_utility"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_chat = chat
        upd.effective_user = make_user(user_id=1)
        ctx = make_context()

        await handlers.help_callback_handler(upd, ctx)

        assert "Utility" in query.edit_message_text.call_args.args[0]

    async def test_help_back_handler_returns_to_main_commands(self, db_path):
        chat = make_chat(chat_id=-100123)
        query = MagicMock()
        query.data = "help_back"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_chat = chat
        upd.effective_user = make_user(user_id=1)
        ctx = make_context()

        await handlers.help_back_handler(upd, ctx)

        assert "Main Commands" in query.edit_message_text.call_args.args[0]

class TestPromotionAnnouncementTextHelper:
    """Refactor: the Waitlist promotion announcement text was copy-pasted
    identically in 3 separate places (button_handler's child-branch
    return path, button_handler's shared master-path, and editevent's
    own limit-raise promotion in handlers.py). Extracted into
    _promotion_announcement_text() so a wording change only needs to
    happen once."""

    def test_person_promotion_text(self, db_path):
        text = event_engine._promotion_announcement_text("-100", "alice", "1", False)
        assert "moved from the Waitlist to Going" in text
        assert "alice" in text or "tg://user?id=1" in text

    def test_guest_promotion_text(self, db_path):
        text = event_engine._promotion_announcement_text("-100", "alice", "1", True)
        assert "one more guest for" in text
        assert "added from the Waitlist" in text

class TestDmAccessHelpSection:
    """Real gap found in an earlier audit and now fixed: dm_access has a
    detailed all_features.description shown when tapping the upgrade
    prompt, but /help previously had NO corresponding section at all -
    someone reading /help could never find this documented anywhere.
    Added a full help_dm_access section, wired into the keyboard, the
    tier-gate defensive check, and the upgrade-info feature map."""

    async def test_dm_access_button_appears_in_keyboard(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        all_texts = [b.text for row in keyboard.inline_keyboard for b in row]
        assert any("DM Access" in t for t in all_texts)

    async def test_free_hub_shows_locked_dm_access_button(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        dm_button = next(b for row in keyboard.inline_keyboard for b in row if "DM Access" in b.text)
        assert "upgrade_info_dm_access" == dm_button.callback_data

    async def test_pro_hub_shows_unlocked_dm_access_section(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        dm_button = next(b for row in keyboard.inline_keyboard for b in row if "DM Access" in b.text)
        assert dm_button.callback_data == "help_dm_access"
        assert "⚡" not in dm_button.text

    async def test_dm_access_section_renders_with_expected_content(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_dm_access"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "switchgroup" in text
        assert "\\\"" not in text  # no stray backslash before literal quotes

    async def test_upgrade_prompt_matches_all_features_description(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "upgrade_info_dm_access"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.upgrade_info_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "sticky group selection" in text
        assert "/switchgroup" in text

class TestLifecycleHelpMentionsPerEventLockIn:
    """Real gap found during a follow-up verification pass: all_features
    descriptions for verification/add_extra_member both mention they're
    'locked in per-event at creation time' (changing the tier later never
    affects an event already running) - a real, important nuance that was
    completely absent from help_lifecycle's own text."""

    async def test_lock_in_nuance_present_in_lifecycle_section(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_lifecycle"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "locked in per\\-event at creation time" in text
        assert "closes the event directly" in text

class TestDistributionHelpShowsLiveShareLimit:
    """Real gaps found and fixed across two rounds of review:
    1) The share-limit mention in help_distribution was initially a
       hardcoded literal, not read live from all_features.limit_count.
    2) limit_count=0 (this project's 'cleared/unlimited' convention) was
       shown as 'up to 0 times' instead of the unlimited message.
    3) The user asked for a "(limit N, remaining K)" format, computed
       fresh from the DB on every /help render - not just the limit
       itself, but this specific chat's actual remaining usage. Since
       shareevent's limit is enforced PER (hub, target) PAIR (counted
       across the hub's entire event history, not just the active
       event - event_shares has UNIQUE(event_id, chat_id) so the same
       event can never re-share to the same target), 'remaining' is
       the hub's most-constrained target right now (db.
       get_shareevent_remaining_for_chat's own docstring covers this
       in full)."""

    async def _render_distribution(self):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_distribution"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()
        await help_system.help_callback_handler(upd, ctx)
        return query.edit_message_text.call_args.args[0]

    async def test_default_shows_full_limit_and_remaining(self, db_path):
        text = await self._render_distribution()
        assert "limit 3, remaining 3" in text

    async def test_remaining_drops_as_real_shares_accumulate(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','P1','👍','❌',2,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','10','-oc','group')")
        conn.commit()

        text = await self._render_distribution()
        assert "limit 3, remaining 2" in text
        assert "remaining 3" not in text

    async def test_updates_live_between_consecutive_calls(self, db_path):
        """No caching - calling /help twice in a row with new usage in
        between must reflect the new state immediately, no restart."""
        text1 = await self._render_distribution()
        assert "remaining 3" in text1

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','P1','👍','❌',2,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','10','-oc','group')")
        conn.commit()

        text2 = await self._render_distribution()
        assert "remaining 2" in text2

    async def test_changed_limit_reflected_live(self, db_path):
        db.update_feature_flag("shareevent", "FREE", limit_count=5, db_path=db_path)
        text = await self._render_distribution()
        assert "limit 5, remaining 5" in text
        assert "limit 3" not in text

    async def test_cleared_limit_shows_unlimited_message(self, db_path):
        db.update_feature_flag("shareevent", "FREE", limit_count=0, db_path=db_path)
        text = await self._render_distribution()
        assert "Currently unlimited" in text
        assert "limit 0" not in text

    async def test_limit_is_relative_to_whichever_chat_help_is_called_in(self, db_path):
        """Limits are computed relative to the chat /help is directly
        called in - matching how the real /shareevent enforcement itself
        works (resolve_hub_chat_id never resolves a child chat up to its
        owning hub, just uses chat.id directly). A child chat owned by a
        PRO hub has no subscription row of its own, so calling /help
        FROM the child shows FREE-tier limits, while calling it from the
        hub itself shows unlimited."""
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO hub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.commit()

        def render(chat_id):
            chat = make_chat(chat_id=chat_id, chat_type="supergroup")
            user = make_user(user_id=1)
            msg = make_message(chat=chat)
            query = MagicMock()
            query.data = "help_distribution"
            query.message = msg
            query.answer = AsyncMock()
            query.edit_message_text = AsyncMock()
            upd = make_update(chat=chat, user=user, message=msg)
            upd.callback_query = query
            ctx = make_context()
            return upd, ctx, query

        upd_hub, ctx_hub, query_hub = render(-100)

        async def _run(upd, ctx, query):
            await help_system.help_callback_handler(upd, ctx)
            return query.edit_message_text.call_args.args[0]

        text_hub = await _run(upd_hub, ctx_hub, query_hub)
        assert "Currently unlimited" in text_hub

        upd_child, ctx_child, query_child = render(-200)
        text_child = await _run(upd_child, ctx_child, query_child)
        assert "limit 3, remaining 3" in text_child

class TestHelpUpdatedForNewFlagsAndStats:
    """Item 8: /help updated to reflect all the flag redesign from items
    4-6 (-w/-waitlist, -ngl/-notgoinglist, -mgl/-sngl/-swl on shareevent)
    and the new /stats command."""

    async def test_main_help_shows_new_newevent_syntax(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "\\-wl" in text
        assert "\\-ngl" in text
        # Old combined syntax must be gone
        assert "\\-limit N \\[visible" not in text

        # Long-form flag names now live behind the main screen's own
        # "More" toggle, not in Event Lifecycle
        msg2 = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg2
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query
        ctx2 = make_context()
        await help_system.help_callback_handler(upd2, ctx2)
        lifecycle_text = query.edit_message_text.call_args.args[0]
        assert "\\-waitlist" in lifecycle_text
        assert "\\-notgoinglist" in lifecycle_text

    async def test_stats_shown_only_on_pro_hub(self, db_path):
        chat_free = make_chat(chat_id=-100123)
        msg_free = make_message(chat=chat_free)
        query_free = MagicMock()
        query_free.data = "help_utility"
        query_free.message = msg_free
        query_free.answer = AsyncMock()
        query_free.edit_message_text = AsyncMock()
        upd_free = make_update(chat=chat_free, message=msg_free)
        upd_free.callback_query = query_free
        ctx_free = make_context()
        await help_system.help_callback_handler(upd_free, ctx_free)
        assert "/stats" not in query_free.edit_message_text.call_args.args[0]

        insert_premium(db_path, chat_id="-100124")
        chat_pro = make_chat(chat_id=-100124)
        msg_pro = make_message(chat=chat_pro)
        query_pro = MagicMock()
        query_pro.data = "help_utility"
        query_pro.message = msg_pro
        query_pro.answer = AsyncMock()
        query_pro.edit_message_text = AsyncMock()
        upd_pro = make_update(chat=chat_pro, message=msg_pro)
        upd_pro.callback_query = query_pro
        ctx_pro = make_context()
        await help_system.help_callback_handler(upd_pro, ctx_pro)
        assert "/stats" in query_pro.edit_message_text.call_args.args[0]

    async def test_distribution_section_shows_new_shareevent_flags(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_distribution"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "\\-mgl" in text
        assert "\\-sngl" in text
        assert "\\-swl" in text
        assert "\\-v\\|" not in text  # old shorthand syntax gone

class TestValidateWaitlistVisibilityFlagHelper:
    """Refactor: extracted -wl/-waitlist's gating logic (previously
    identical code duplicated inline in both newevent and editevent)
    into a shared helper, mirroring _validate_limit_flag's own
    established pattern right above it."""

    async def test_free_hub_rejected_with_message(self, db_path):
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        msg = make_message(chat=chat)
        result = await handlers._validate_waitlist_visibility_flag(msg, "-1", "visible")
        assert result is None
        assert "requires a higher tier" in msg.reply_text.call_args.args[0]

    async def test_pro_hub_returns_value_unchanged(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        msg = make_message(chat=chat)
        result = await handlers._validate_waitlist_visibility_flag(msg, "-1", "onlycount")
        assert result == "onlycount"
        msg.reply_text.assert_not_called()

class TestValidateClickabilityFlagHelper:
    """Refactor: extracted -clc/-clickability's gating logic (identical
    code duplicated inline in both newevent and editevent since -clc
    became a gated feature, item 3) into a shared helper, mirroring
    _validate_waitlist_visibility_flag's exact pattern."""

    async def test_free_hub_rejected_with_message(self, db_path):
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        msg = make_message(chat=chat)
        result = await handlers._validate_clickability_flag(msg, "-1", "off")
        assert result is None
        assert "requires a higher tier" in msg.reply_text.call_args.args[0]

    async def test_pro_hub_returns_value_unchanged(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        msg = make_message(chat=chat)
        result = await handlers._validate_clickability_flag(msg, "-1", "off")
        assert result == "off"
        msg.reply_text.assert_not_called()

class TestHelpMentionsClickabilityFlag:
    """Item 3, help update: /help reflects the new -clc/-clickability
    flag across /newevent, /editevent, and /shareevent."""

    async def test_main_help_shows_clc_syntax(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "\\-clc" in text

        msg2 = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg2
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query
        ctx2 = make_context()
        await help_system.help_callback_handler(upd2, ctx2)
        lifecycle_text = query.edit_message_text.call_args.args[0]
        assert "\\-clickability" in lifecycle_text

    async def test_distribution_section_shows_clc_syntax(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_flags_distribution_expand"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "\\-clc" in text
        assert "\\-clickability" in text

class TestHelpReflectsClickabilityGating:
    """Item 4: /help correctly reflects clickability's new gated status
    (item 3) - "Requires a higher tier" for -clc specifically, while
    -ngl (a genuinely different, still-ungated flag) correctly keeps
    saying "ungated at every tier". A prior check was a false alarm:
    the phrase legitimately belongs to -ngl's own description, not a
    leftover from -clc."""

    async def test_main_help_clc_line_says_gated_not_ungated(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        clc_line = next(l for l in text.split("\n") if l.startswith("\\-clc \\|"))
        assert "Requires a higher tier" in clc_line
        assert "ungated" not in clc_line

    async def test_main_help_ngl_line_still_says_ungated(self, db_path):
        """-ngl was never gated by item 3 - its own line must NOT claim
        'Requires a higher tier' (unlike -wl and -clc, which both do)."""
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        ngl_line = next(l for l in text.split("\n") if l.startswith("\\-ngl \\|"))
        assert "Requires a higher tier" not in ngl_line

    async def test_distribution_section_clc_line_says_gated(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_flags_distribution_expand"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        clc_line = next(l for l in text.split("\n") if l.startswith("\\-clc \\|"))
        assert "Requires a higher tier" in clc_line

class TestHelpAuditFindings:
    """Full /help audit against every registered command and flag
    (main.py's CommandHandler list, parse_event_args/
    parse_shareevent_args' flag sets). Found and fixed one real gap:
    /refreshusersall was a real, standalone command (no args, PRO-gated
    via 'monitoring', covers hub + every monitored child) but only ever
    appeared in passing within help_monitoring's prose ("...can be
    synced with /refreshusersall"), never with its own explicit
    description line - unlike /refreshusers, which does get one in
    help_users. Everything else audited (owner-only section via
    /help -a, /waitlist, /setsheet, /stats, every newevent/editevent/
    shareevent flag) was already correctly documented."""

    async def test_refreshusers_all_has_its_own_help_line(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_monitoring"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "/refreshusers \\-all \\[\\-d\\] \\- Sync user list" in text
        assert "Chatname: joined N, left M" in text, "the -d option is explained"

    async def test_owner_help_documents_all_four_owner_commands(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            chat = make_chat(chat_id=-1)
            user = make_user(user_id=1)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(args=["-o"])

            await help_system.help_command(upd, ctx)

            text = "".join(help_system._build_owner_help_text(c) for c, _ in help_system.OWNER_HELP_CATEGORIES)
            for cmd in ["/setsub", "/allgroups", "/allchannels", "/updatefeature"]:
                assert cmd in text

class TestHelpDefensiveCheckMatchesButtonRendering:
    """Real bug found from a user screenshot: the Aliases button
    correctly rendered UNLOCKED (no PRO badge) after an admin lowered
    "aliases" to FREE via /updatefeature, but clicking it still showed
    "This section is PRO-only" - the defensive re-check in
    help_callback_handler hardcoded a blunt is_premium() (PRO/FREE
    split only), completely unaware of any per-feature min_tier
    override made via /updatefeature, while the button's own rendering
    correctly used has_feature() (which DOES respect the override).
    Fixed by making the defensive check use the exact same
    has_feature()-based logic as the button rendering, via the same
    _BUTTON_FEATURE_MAP - keeping both permanently in sync."""

    async def test_lowered_feature_tier_no_longer_falsely_blocked(self, db_path):
        db.update_feature_flag("aliases", "FREE", db_path=db_path)
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)

        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()
        await help_system.help_command(upd, ctx)
        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        aliases_btn = next(b for row in keyboard.inline_keyboard for b in row if "Aliases" in b.text)
        assert "PRO" not in aliases_btn.text  # button correctly shows unlocked
        assert aliases_btn.callback_data == "help_alias"

        msg2 = make_message(chat=chat)
        query = MagicMock()
        query.data = aliases_btn.callback_data
        query.message = msg2
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query
        ctx2 = make_context()

        await help_system.help_callback_handler(upd2, ctx2)

        assert query.edit_message_text.called, "Click must succeed - the hub genuinely has this feature"

    @pytest.mark.parametrize("section,feature_key", [
        ("help_alias", "aliases"),
        ("help_monitoring", "monitoring"),
        ("help_dm_access", "dm_access"),
    ])
    async def test_genuine_free_hub_still_correctly_blocked(self, db_path, section, feature_key):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = section
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        query.answer.assert_called_once_with("This section is PRO-only.", show_alert=True)
        assert not query.edit_message_text.called

class TestSendPromotionAnnouncementsHelper:
    """Refactor: extracted from button_handler's own body - the exact
    same announcement-sending loop (main waitlist_promotion +
    extra_promotions) was copy-pasted identically in both the
    child-chat return path and the master-path return, introduced when
    dropall was added (items 7+8)."""

    async def test_sends_main_promotion_only(self, db_path):
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()

        await event_engine._send_promotion_announcements(
            ctx, ("-100", "alice", "1", False), []
        )

        ctx.bot.send_message.assert_called_once()
        assert ctx.bot.send_message.call_args.kwargs["chat_id"] == -100

    async def test_sends_main_plus_extras_in_order(self, db_path):
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()

        await event_engine._send_promotion_announcements(
            ctx,
            ("-100", "alice", "1", False),
            [("-100", "bob", "2", False), ("-100", "carol", "3", True)],
        )

        assert ctx.bot.send_message.call_count == 3

    async def test_no_promotions_sends_nothing(self, db_path):
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()

        await event_engine._send_promotion_announcements(ctx, None, [])

        ctx.bot.send_message.assert_not_called()

    async def test_send_failure_for_one_does_not_block_the_rest(self, db_path):
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock(side_effect=[Exception("rate limited"), None])

        await event_engine._send_promotion_announcements(
            ctx, ("-100", "alice", "1", False), [("-100", "bob", "2", False)]
        )

        assert ctx.bot.send_message.call_count == 2

class TestHelpFlagsGroupedByVocabulary:
    """Item 1: -wl and -ngl share the same visible|hidden|onlycount
    vocabulary - instead of repeating the same 3-line breakdown under
    each flag separately, the Event Lifecycle section (help_lifecycle)
    describes each flag's own purpose in one line, then explains what
    visible/onlycount/hidden mean ONCE in a shared block, plus a single
    consolidated defaults summary at the bottom. This whole block later
    moved out of the top-level /help text into Event Lifecycle to keep
    the main screen short - see TestHelpNeweventContentMovedToLifecycle."""

    async def test_shared_vocabulary_explained_once(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        # The 3-mode explanation block appears exactly once, not once per flag
        assert text.count("shared by \\-wl and \\-ngl") == 1
        assert text.count("onlycount \\- shows just the total count, no names") == 1

    async def test_defaults_summary_present(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "Defaults:" in text
        assert "\\-wl hidden" in text
        assert "\\-ngl visible" in text
        assert "\\-clc on" in text

    async def test_wl_and_clc_still_show_gating_individually(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_expand_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        wl_line = next(l for l in text.split("\n") if l.startswith("\\-wl \\|"))
        clc_line = next(l for l in text.split("\n") if l.startswith("\\-clc \\|"))
        assert "Requires a higher tier" in wl_line
        assert "Requires a higher tier" in clc_line

class TestHelpNeweventContentMovedToLifecycle:
    """The main /help screen previously packed the full -newevent/
    -editevent flag breakdown (flag purposes, shared vocabulary,
    defaults) directly into the top-level text - 1803 chars just for
    that block, before any navigation. Moved the detailed prose into
    the Event Lifecycle section (which already covered the event
    post's buttons) - the main screen now only shows bare syntax lines
    plus a pointer, letting someone see every top-level command at a
    glance without scrolling past one command's full flag reference."""

    async def test_main_help_is_significantly_shorter(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert len(text) < 1000  # was 1803 chars before this change

    async def test_main_help_still_has_bare_syntax_and_pointer(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "/newevent" in text
        assert "/editevent" in text
        assert "Event Lifecycle" in text

    async def test_lifecycle_has_only_buttons_flags_moved_to_main_toggle(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_lifecycle"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "Going / Not Going" in text  # buttons content preserved
        assert "\\-wl \\| \\-waitlist" not in text  # flags no longer duplicated here

        # Flags now live behind the main screen's own toggle instead
        msg2 = make_message(chat=chat)
        query2 = MagicMock()
        query2.data = "help_expand_newevent"
        query2.message = msg2
        query2.answer = AsyncMock()
        query2.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query2
        await help_system.help_callback_handler(upd2, make_context())
        expanded_text = query2.edit_message_text.call_args.args[0]
        assert "\\-wl \\| \\-waitlist" in expanded_text

class TestHelpDmAccessSimplified:
    """Item 2: help_dm_access was too verbose (5 paragraphs explaining
    FREE-vs-PRO behavior) - simplified to just the feature's essence,
    since this section is only ever reached by hubs that already HAVE
    the feature (a FREE hub sees the locked button + upgrade_info card
    instead, never this detailed text) - explaining the "unavailable"
    case here was redundant with the button-lock mechanism itself."""

    async def test_dm_access_text_is_short_and_focused(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_dm_access"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "/switchgroup" in text
        assert "FREE hubs must run" not in text  # old verbose explanation removed

    async def test_dm_access_button_locked_on_free_hub(self, db_path):
        chat = make_chat(chat_id=-1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await handlers.help_command(upd, ctx)

        kb = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        btn = next(b for row in kb.inline_keyboard for b in row if "DM Access" in b.text)
        assert "⚡" in btn.text
        assert btn.callback_data == "upgrade_info_dm_access"

class TestHelpOwnerFlagReducedToTwoForms:
    """/help's owner-only flag is -o / -owner (renamed from -a / -admin). The old forms
    and the double-dash forms must NOT work. Gated on OWNER_USER_IDS."""

    async def test_short_form_still_works(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["-o"])

        with patch("help_system.OWNER_USER_IDS", [1]):
            await help_system.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Owner\\-Only Commands" in text

    async def test_new_long_form_works(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["-owner"])

        with patch("help_system.OWNER_USER_IDS", [1]):
            await help_system.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Owner\\-Only Commands" in text

    @pytest.mark.parametrize("removed_flag", ["--admin", "--owner", "-a", "-admin"])
    async def test_removed_forms_no_longer_work(self, db_path, removed_flag):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[removed_flag])

        with patch("help_system.OWNER_USER_IDS", [1]):
            await help_system.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Owner\\-Only Commands" not in text

    async def test_still_gated_on_owner_ids(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=999)  # not an owner
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["-owner"])

        with patch("help_system.OWNER_USER_IDS", [1]):
            await help_system.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Owner\\-Only Commands" not in text

class TestOwnerHelpSingleToggle:
    """The owner-only screen (only reachable via /help -a) now has a
    SINGLE toggle for the whole screen, not a 2-way accordion between
    /updatefeature and /allgroups - expanding shows BOTH commands'
    flag details together, matching the requirement that every screen
    has exactly one "More about Flags" button regardless of how many
    flagged commands it covers."""

    async def test_owner_help_now_has_a_keyboard(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            chat = make_chat(chat_id=-1)
            user = make_user(user_id=1)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(args=["-o"])

            await help_system.help_command(upd, ctx)

            assert msg.reply_text.call_args.kwargs.get("reply_markup") is not None

    async def _click(self, data, user_id=1):
        chat = make_chat(chat_id=-1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = data
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=make_user(user_id=user_id), message=msg)
        upd.callback_query = query
        await help_system.help_callback_handler(upd, make_context())
        return query

    async def test_expanding_a_category_shows_its_flag_details(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            query = await self._click("help_owner_data_more")
            text = query.edit_message_text.call_args.args[0]
            assert "only PRO\\-tier groups" in text
            keyboard = query.edit_message_text.call_args.kwargs.get("reply_markup")
            assert "Hide Flags" in keyboard.inline_keyboard[0][0].text
            assert keyboard.inline_keyboard[-1][0].callback_data == "help_owner_menu"

            query = await self._click("help_owner_access_more")
            assert "the minimum tier required to use this feature" in query.edit_message_text.call_args.args[0]

    async def test_collapse_hides_the_details(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            query = await self._click("help_owner_access_less")
            text = query.edit_message_text.call_args.args[0]
            assert "the minimum tier required to use this feature" not in text
            keyboard = query.edit_message_text.call_args.kwargs.get("reply_markup")
            assert "MORE about Flags" in keyboard.inline_keyboard[0][0].text

    async def test_category_without_flags_has_only_a_back_button(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            query = await self._click("help_owner_utility")
            assert "/geminimodel" in query.edit_message_text.call_args.args[0]
            rows = query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
            assert [r[0].callback_data for r in rows] == ["help_owner_menu"]

    async def test_back_returns_to_the_category_menu(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            query = await self._click("help_owner_menu")
            assert query.edit_message_text.call_args.args[0] == help_system._build_owner_help_text()
            rows = query.edit_message_text.call_args.kwargs["reply_markup"].inline_keyboard
            assert sum(len(r) for r in rows) == len(help_system.OWNER_HELP_CATEGORIES)

    async def test_non_owner_blocked_from_toggle(self, db_path):
        with patch("help_system.OWNER_USER_IDS", [1]):
            chat = make_chat(chat_id=-1)
            user = make_user(user_id=999)  # not in OWNER_USER_IDS
            msg = make_message(chat=chat)
            query = MagicMock()
            query.data = "help_owner_access"
            query.message = msg
            query.answer = AsyncMock()
            query.edit_message_text = AsyncMock()
            upd = make_update(chat=chat, user=user, message=msg)
            upd.callback_query = query

            await help_system.help_callback_handler(upd, make_context())

            assert query.edit_message_text.call_args is None
            query.answer.assert_any_call("This section is owner-only.", show_alert=True)

class TestOwnerHelpMentionsLockbotAndDmOnly:
    """Real gap found: /lockbot was implemented and registered, but
    never added to /help -a's own owner-only text - an owner would have
    no way to discover the command exists except by reading the source
    or being told directly. Also verifies the DM-only requirement
    (added for all owner-only commands in the same session) is
    mentioned in the text, since a stale help screen claiming these
    work anywhere would be actively misleading."""

    def test_lockbot_is_listed(self):
        text = help_system._build_owner_help_text("settings")
        assert "/lockbot on\\|off" in text

    def test_dm_only_requirement_is_mentioned(self):
        text = help_system._build_owner_help_text()
        assert "only works from a dm" in text.lower()
        assert "🔒 /lockbot" in help_system._build_owner_help_text("settings")

    def test_lockbot_describes_current_notification_and_voting_exemption(self):
        """Item 4 (help audit): the old wording said the bot 'ignores'
        non-owners while locked, which is stale - it now sends an
        explicit notice, and Going/Not Going/ADD/Drop/ALL still work
        for everyone on an already-posted event."""
        text = help_system._build_owner_help_text("settings")
        assert "explicit notice, not silence" in text
        assert "Going/Not Going/ADD/Drop/ALL" in text

class TestSetsheetHelpMarkedDmOnly:
    """Real gap found: /switchgroup's help line already had a
    "(DM only)" marker, but /setsheet's own help line didn't, even
    though setsheet became Type 3 (DM only) too in the same session."""

    async def test_setsheet_help_line_has_dm_only_marker(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_utility"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "/setsheet \\(DM only\\)" in text
