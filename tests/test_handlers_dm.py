"""
Handler tests: DM routing: the group picker, /start, /alias, /monitor, command logging.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── /setalias, /removealias, /listalias ───────────────────────────────────────

class TestAliasCommands:

    @pytest.fixture(autouse=True)
    def _premium_hub(self, db_path):
        # These tests exercise the alias LOGIC itself, which is now
        # premium-gated - make the default test hub (-100123) premium so
        # the gate doesn't block them. Gating itself is covered separately
        # in TestPremiumGating below.
        insert_premium(db_path, chat_id="-100123")

    def _insert_alias(self, db_path, alias, chat_id="-200"):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO sub_chats (chat_id, alias) VALUES (?, ?)", (chat_id, alias)
        )
        conn.commit()
        conn.close()

    async def test_removealias_deletes_alias(self, db_path):
        self._insert_alias(db_path, "myalias")

        chat = make_chat()
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["myalias"])

        await handlers.removealias(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM sub_chats WHERE alias = 'myalias'")
        assert cursor.fetchone() is None
        conn.close()

    async def test_removealias_unknown_alias_replies_error(self, db_path):
        chat = make_chat()
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["nonexistent"])

        await handlers.removealias(upd, ctx)

        msg.reply_text.assert_awaited_once()

    async def test_removealias_no_args_replies_error(self, db_path):
        chat = make_chat()
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=[])

        await handlers.removealias(upd, ctx)

        msg.reply_text.assert_awaited_once()

    async def test_listalias_empty_replies_no_aliases(self, db_path):
        chat = make_chat()
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.listalias(upd, ctx)

        msg.reply_text.assert_awaited_once()

# ── DM-based hub resolution (hub_resolver.py) ───────────────────────────────

class TestHubResolver:
    """
    Covers resolve_hub_chat_id() and the group-picker replay flow, using
    /alias list as the concrete command under test (any of the 7 wired
    commands would exercise the same underlying mechanism).
    """

    async def test_inside_a_group_resolves_immediately_unchanged(self, db_path):
        """From inside a group chat, behavior must be identical to before
        this feature existed - no DM/admin-lookup logic runs at all."""
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO sub_chats (chat_id, alias, owner_chat_id) VALUES ('-999','downtown','-100123')")
        conn.commit()
        conn.close()

        import aliases
        bot  = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["list"])

        await aliases.alias_command(upd, ctx)

        bot.get_chat_member.assert_not_awaited()
        reply = msg.reply_text.call_args.args[0]
        assert "downtown" in reply

    async def test_dm_with_no_admin_groups_is_told_plainly(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type) VALUES ('-100111','Football','FREE')")
        conn.commit()
        conn.close()

        import aliases
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))  # not admin

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=["list"])

        await aliases.alias_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "not an admin" in reply.lower()

    async def test_dm_with_exactly_one_admin_group_resolves_immediately(self, db_path):
        insert_premium(db_path, chat_id="-100111")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("INSERT INTO sub_chats (chat_id, alias, owner_chat_id) VALUES ('-999','downtown','-100111')")
        conn.commit()
        conn.close()

        import aliases
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=["list"])

        await aliases.alias_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "downtown" in reply, "should resolve straight to the only admin group, no picker shown"

    async def test_dm_with_multiple_admin_groups_shows_picker_and_stashes_command(self, db_path):
        insert_premium(db_path, chat_id="-100111")
        insert_premium(db_path, chat_id="-100222")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("UPDATE all_groups SET chat_name='Basketball' WHERE chat_id='-100222'")
        conn.commit()
        conn.close()

        import aliases
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=["list"])

        await aliases.alias_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup")
        assert keyboard is not None, "must show an inline picker for 2+ admin groups"
        names = [b.text for row in keyboard.inline_keyboard for b in row]
        assert "Football" in names and "Basketball" in names
        assert ctx.user_data["pending_hub_command"] == {"command": "alias", "args": ["list"]}  # the real command name

    async def test_picking_a_group_replays_the_command_for_that_group_only(self, db_path):
        """The end-to-end flow: DM -> picker -> button tap -> the original
        command re-runs scoped to ONLY the chosen group's data."""
        insert_premium(db_path, chat_id="-100111")
        insert_premium(db_path, chat_id="-100222")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("UPDATE all_groups SET chat_name='Basketball' WHERE chat_id='-100222'")
        conn.execute("INSERT INTO sub_chats (chat_id, alias, owner_chat_id) VALUES ('-999','footballalias','-100111')")
        conn.execute("INSERT INTO sub_chats (chat_id, alias, owner_chat_id) VALUES ('-888','hoopsalias','-100222')")
        conn.commit()
        conn.close()

        import aliases, hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=["list"])

        await aliases.alias_command(upd, ctx)
        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup")
        football_button = next(b for row in keyboard.inline_keyboard for b in row if b.text == "Football")

        query = MagicMock()
        query.data = football_button.callback_data
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message = make_message(chat=dm_chat)
        upd2 = MagicMock()
        upd2.callback_query = query
        # Matches real Telegram: update.message is None for a pure
        # callback-query update - the real message lives at query.message.
        upd2.message = None

        await hub_resolver.hub_pick_callback_handler(upd2, ctx)

        final_reply = query.message.reply_text.call_args.args[0]
        assert "footballalias" in final_reply
        assert "hoopsalias" not in final_reply, "must only show the CHOSEN group's data, not both"

class TestStartCommand:
    """/start lists the user's admin groups (or says plainly they have none)."""

    async def test_lists_admin_groups(self, db_path):
        insert_premium(db_path, chat_id="-100111")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.commit()
        conn.close()

        import hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=[])

        await hub_resolver.start_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Football" in reply
        assert ctx.user_data["selected_hub_chat_id"] == "-100111", \
            "the only admin group should be auto-selected, no need to ask"

    async def test_shows_picker_immediately_with_multiple_admin_groups(self, db_path):
        """
        The very first interaction (/start) must ask which group to work
        with when the user administers more than one, not just list names
        informationally.
        """
        insert_premium(db_path, chat_id="-100111")
        insert_premium(db_path, chat_id="-100222")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("UPDATE all_groups SET chat_name='Basketball' WHERE chat_id='-100222'")
        conn.commit()
        conn.close()

        import hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=[])

        await hub_resolver.start_command(upd, ctx)

        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup")
        assert keyboard is not None, "must show a picker, not just an informational list"
        names = [b.text for row in keyboard.inline_keyboard for b in row]
        assert "Football" in names and "Basketball" in names
        assert "selected_hub_chat_id" not in ctx.user_data, "must wait for an explicit pick"

    async def test_tells_the_truth_when_not_admin_anywhere(self, db_path):
        import hub_resolver
        bot = make_bot()

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=[])

        await hub_resolver.start_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "don't see you as an admin" in reply

    async def test_shows_dm_only_error_when_run_inside_a_group(self, db_path):
        """/start is only meaningful in a DM - running it inside a group
        now gives an explicit error (not silence), per the Type 3
        (DM-only) command classification."""
        import hub_resolver
        bot  = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        await hub_resolver.start_command(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "only works in a DM" in msg.reply_text.call_args.args[0]

    async def test_finds_groups_only_known_via_main_group_users(self, db_path):
        """
        Regression test: a group the bot was added to BEFORE all_groups
        existed has no row there at all - only in main_group_users (which
        has existed since v2.0). /start (and resolve_hub_chat_id) must
        still find it via that fallback, not just all_groups.
        """
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100999','alice','1','active')"
        )
        conn.commit()
        conn.close()

        import hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Old Legacy Group", username=None))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg     = make_message(chat=dm_chat)
        upd     = make_update(chat=dm_chat, message=msg)
        ctx     = make_context(bot=bot, args=[])

        await hub_resolver.start_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Old Legacy Group" in reply

class TestStickyHubSelection:
    """
    Once a group is picked (or auto-detected as the only option) for a DM
    conversation, it should "stick" for every following DM command without
    asking again - until /switchgroup is used.
    """

    async def test_second_command_reuses_the_first_selection_no_relookup(self, db_path):
        insert_premium(db_path, chat_id="-100111")
        insert_premium(db_path, chat_id="-100222")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("UPDATE all_groups SET chat_name='Basketball' WHERE chat_id='-100222'")
        conn.commit()
        conn.close()

        import hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        ctx = make_context(bot=bot, args=[])  # same ctx.user_data across both calls

        msg1 = make_message(chat=dm_chat)
        upd1 = make_update(chat=dm_chat, message=msg1)
        await users_cmds.listusers(upd1, ctx)
        keyboard = msg1.reply_text.call_args.kwargs.get("reply_markup")
        button = next(b for row in keyboard.inline_keyboard for b in row if b.text == "Football")

        query = MagicMock()
        query.data = button.callback_data
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        query.message = make_message(chat=dm_chat)
        cb_upd = MagicMock()
        cb_upd.callback_query = query
        cb_upd.message = None
        await hub_resolver.hub_pick_callback_handler(cb_upd, ctx)

        assert ctx.user_data["selected_hub_chat_id"] == "-100111"

        bot.get_chat_member.reset_mock()
        msg2 = make_message(chat=dm_chat)
        upd2 = make_update(chat=dm_chat, message=msg2)
        await users_cmds.listusers(upd2, ctx)

        bot.get_chat_member.assert_not_awaited()
        assert msg2.reply_text.call_args.kwargs.get("reply_markup") is None, \
            "second command must NOT show a picker again"

    async def test_switchgroup_clears_selection_and_shows_picker(self, db_path):
        insert_premium(db_path, chat_id="-100111")
        insert_premium(db_path, chat_id="-100222")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name='Football' WHERE chat_id='-100111'")
        conn.execute("UPDATE all_groups SET chat_name='Basketball' WHERE chat_id='-100222'")
        conn.commit()
        conn.close()

        import hub_resolver
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        ctx = make_context(bot=bot, args=[])
        ctx.user_data["selected_hub_chat_id"] = "-100111"

        msg = make_message(chat=dm_chat)
        upd = make_update(chat=dm_chat, message=msg)
        await hub_resolver.switchgroup_command(upd, ctx)

        assert "selected_hub_chat_id" not in ctx.user_data
        keyboard = msg.reply_text.call_args.kwargs.get("reply_markup")
        assert keyboard is not None

    async def test_switchpick_button_sets_new_selection_without_replaying_a_command(self, db_path):
        import hub_resolver
        bot = make_bot()
        ctx = make_context(bot=bot, args=[])

        query = MagicMock()
        query.data = "switchpick_-100222"
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query

        await hub_resolver.hub_pick_callback_handler(upd, ctx)

        assert ctx.user_data["selected_hub_chat_id"] == "-100222"
        query.edit_message_text.assert_awaited_once()

class TestShareeventFromDM:
    """/shareevent previously hard-rejected anything but a group/supergroup
    chat type - it must now work from a DM too, via hub resolution."""

    async def test_shareevent_works_from_dm(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id="-100111")
        insert_premium(db_path, chat_id="-100111")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO sub_chats (chat_id, alias, owner_chat_id, chat_type) VALUES ('-200','downtown','-100111','group')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Downtown", type="group"))

        dm_chat = make_chat(chat_id=555555, chat_type="private")
        msg = make_message(chat=dm_chat)
        upd = make_update(chat=dm_chat, message=msg)
        ctx = make_context(bot=bot, args=["downtown"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT event_id, chat_id FROM event_shares").fetchall()
        assert rows == [("ev1", "-200")]

class TestLogCommandUsageHandler:
    """main.log_command_usage_handler logs every command, including DMs (unlike track_command_interaction)."""

    async def test_logs_command_in_group_with_full_text(self, db_path):
        import main as main_mod
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        upd = MagicMock()
        upd.effective_chat = chat
        upd.effective_message = MagicMock(text="/newevent Friday Football -date 25.12.2026")
        upd.effective_user = make_user(user_id=42)
        upd.effective_user.is_bot = False
        ctx = MagicMock()

        await main_mod.log_command_usage_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT chat_id, command, command_text FROM command_log").fetchall()
        assert rows == [("-100123", "newevent", "/newevent Friday Football -date 25.12.2026")]

    async def test_logs_command_in_dm_too(self, db_path):
        import main as main_mod
        chat = make_chat(chat_id=555555, chat_type="private")
        upd = MagicMock()
        upd.effective_chat = chat
        upd.effective_message = MagicMock(text="/plan")
        upd.effective_user = make_user(user_id=42)
        upd.effective_user.is_bot = False
        ctx = MagicMock()

        await main_mod.log_command_usage_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT chat_id, command FROM command_log WHERE chat_id='555555'").fetchall()
        assert rows == [("555555", "plan")]

    async def test_skips_bot_senders(self, db_path):
        import main as main_mod
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        upd = MagicMock()
        upd.effective_chat = chat
        upd.effective_message = MagicMock(text="/newevent")
        bot_user = make_user(user_id=999)
        bot_user.is_bot = True
        upd.effective_user = bot_user
        ctx = MagicMock()

        await main_mod.log_command_usage_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute("SELECT COUNT(*) FROM command_log").fetchone()
        assert rows[0] == 0

class TestUseridChatid:
    """Previously had zero test coverage despite being live, user-facing
    commands - both trivially cheap to cover."""

    async def test_userid_returns_the_callers_own_id(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=987654)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()

        await handlers.userid(upd, ctx)

        assert "987654" in msg.reply_text.call_args.args[0]

    async def test_chatid_returns_the_current_chats_id(self, db_path):
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()

        await handlers.chatid(upd, ctx)

        assert "-100123" in msg.reply_text.call_args.args[0]

class TestAddmonitorRequiresBotAdmin:
    """Real gap found and fixed: /addmonitor previously only checked that
    the bot was a MEMBER of the target chat, not an ADMIN. Per Telegram's
    own documented requirement, chat_member updates about OTHER users
    (needed for auto-tracking new joiners without a button click) are only
    delivered when the bot itself is an admin in that chat - a bot that's
    only a regular member would silently never notice anyone new joining,
    with no indication to the admin that monitoring wasn't actually
    working. Now checked upfront with a clear, actionable error.

    addmonitor makes exactly 2 sequential get_chat_member calls in this
    order: (1) the calling user's admin status in the MAIN chat, (2) the
    BOT's own status in the TARGET chat - and, only if that passes, a 3rd
    call for the calling user's admin status in the TARGET chat. Mocking
    by argument-matching turned out to be fragile in ways not fully
    understood (a real pytest run showed non-deterministic results not
    reproducible in isolated re-runs) - using an ORDERED side_effect list
    instead removes argument-matching from the equation entirely: each
    call just gets the next value in sequence, with zero room for
    ambiguity regardless of what values chat_id/user_id actually carry.
    """

    async def _setup_hub(self, db_path):
        insert_premium(db_path, chat_id="-100")

    async def test_bot_only_regular_member_is_rejected(self, db_path):
        await self._setup_hub(db_path)

        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # (1) caller admin in main chat
            MagicMock(status="member"),         # (2) bot only a regular member in target
        ])
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await monitors.addmonitor(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Bot must be an" in text
        assert "admin" in text
        assert bot.get_chat_member.call_count == 2  # never reached the 3rd (caller-in-target) check

    async def test_bot_admin_in_target_chat_succeeds(self, db_path):
        await self._setup_hub(db_path)

        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # (1) caller admin in main chat
            MagicMock(status="administrator"),  # (2) bot is admin in target
            MagicMock(status="administrator"),  # (3) caller admin in target too
        ])
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await monitors.addmonitor(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Bot must be an" not in text
        assert "Added monitor" in text

    async def test_bot_is_creator_of_target_chat_also_succeeds(self, db_path):
        """'creator' status counts as admin-equivalent, not just
        'administrator' specifically."""
        await self._setup_hub(db_path)

        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # (1) caller admin in main chat
            MagicMock(status="creator"),        # (2) bot is creator of target
            MagicMock(status="administrator"),  # (3) caller admin in target too
        ])
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await monitors.addmonitor(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Bot must be an" not in text

    async def test_bot_not_in_target_chat_at_all_still_gives_the_original_error(self, db_path):
        """The pre-existing 'bot is not a member' check (a different,
        earlier failure mode) must still work correctly and not get
        confused with the new admin-specific check."""
        await self._setup_hub(db_path)

        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # (1) caller admin in main chat
            Exception("Chat not found"),        # (2) bot isn't even in the target chat
        ])
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await monitors.addmonitor(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "not a member" in text

class TestAliasMessageConsistencyFixes:
    """setalias's duplicate-alias message was missing the warning icon and
    MarkdownV2 escaping (the only unescaped message in the file);
    removealias used an inconsistent 🔍 icon instead of ❌ like every other
    'not found' message in the project. Both now name the specific alias
    for better detail too."""

    async def test_duplicate_alias_message_has_warning_icon(self, db_path):
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','existingalias')")
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="New Target"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-300", "existingalias"])

        await aliases.setalias(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "⚠️" in text
        assert "existingalias" in text

    async def test_removealias_not_found_uses_x_icon(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["doesnotexist"])

        await aliases.removealias(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "❌" in text
        assert "🔍" not in text
        assert "doesnotexist" in text

class TestSilentPermissionDenialNowGivesFeedback:
    """Real gap found and fixed: two places in button_handler silently
    returned with zero feedback when a click was blocked for lacking
    permission - every OTHER permission-denial path in the project gives
    explicit feedback, this was the only exception."""

    async def _click(self, action, chat_id, uid, username):
        query = _make_fake_button_query(f"{action}_ev1", chat_id, uid, username)
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()
        ctx.bot.edit_message_text = AsyncMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        def _discard_task(coro):
            coro.close()
            return MagicMock()

        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)
        return query

    async def test_random_non_admin_non_creator_gets_feedback_on_cancel(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, created_by_user_id)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','42')"""
        )
        conn.commit()

        query = await self._click("cancel", "-100", 999, "random")

        assert query.answer.call_args.kwargs.get("show_alert") is True
        assert "Only group admins" in query.answer.call_args.kwargs.get("text", "")

    async def test_admin_only_action_in_child_chat_gives_feedback(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.commit()

        query = await self._click("kick", "-200", 999, "random")

        assert query.answer.call_args.kwargs.get("show_alert") is True
        assert "main event post" in query.answer.call_args.kwargs.get("text", "")

    async def test_creator_still_gets_no_feedback_needed_for_close(self, db_path):
        """Sanity check: the fix doesn't break the legitimate case - the
        event's own creator closing it should NOT trigger the new alert."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, created_by_user_id)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','42')"""
        )
        conn.commit()

        query = await self._click("close", "-100", 42, "creator")

        await asyncio.sleep(0)       # the plain answer is sent in the background
        assert query.answer.call_args.kwargs.get("show_alert") is not True

class TestAddmonitorStoresResolvedChatId:
    """Real bug found and fixed: /addmonitor stored the RAW user-typed
    target_chat_id (could be a @username, especially common for channels
    with public usernames) instead of the RESOLVED numeric chat_info.id
    from the live get_chat() call that was already being made. Any
    downstream int(chat_id) call - most notably /refreshusersall's
    per-monitor processing loop - would crash on the non-numeric stored
    value, silently caught and skipped, meaning a channel added via
    @username would never get anyone added by /refreshusersall."""

    async def test_username_input_stores_resolved_numeric_id(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat = AsyncMock(return_value=MagicMock(id=-1009876543210, title="My Channel", type="channel"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["@mychannel"])

        await monitors.addmonitor(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT chat_id FROM sub_chats WHERE owner_chat_id='-100'").fetchone()
        assert row == ("-1009876543210",)
        int(row[0])  # must not raise - confirms refreshusersall's int() call would succeed

    async def test_numeric_input_still_works_normally(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat = AsyncMock(return_value=MagicMock(id=-200, title="Downtown", type="supergroup"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await monitors.addmonitor(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT chat_id FROM sub_chats WHERE owner_chat_id='-100'").fetchone()
        assert row == ("-200",)
