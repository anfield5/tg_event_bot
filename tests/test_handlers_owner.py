"""
Handler tests: Owner commands (/setsub, /updatefeature, /showtable, /lockbot, /allgroups, /allchannels), /setsheet, /plan and the PRO / feature gates.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── Premium gating: Aliases / Monitoring ───────────────────────────────────────

class TestPremiumGating:
    """
    Aliases (/setalias, /removealias, /listalias) and Monitoring
    (/addmonitor, /removemonitor, /listmonitors) are premium-only. Free
    hubs must be blocked with an explanatory message; premium hubs proceed
    normally (the underlying behavior itself is covered by TestAliasCommands
    and stays unaffected).
    """

    FREE_CHAT_ID = "-100123"

    async def _assert_blocked(self, msg):
        msg.reply_text.assert_awaited_once()
        reply = msg.reply_text.call_args.args[0]
        assert "pro" in reply.lower()

    async def test_setalias_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["-200", "downtown"])

        await handlers.setalias(upd, ctx)
        await self._assert_blocked(msg)

        # And it must not have actually created anything
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM hub_chats")
        count = cursor.fetchone()[0]
        conn.close()
        assert count == 0

    async def test_removealias_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["downtown"])

        await handlers.removealias(upd, ctx)
        await self._assert_blocked(msg)

    async def test_listalias_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.listalias(upd, ctx)
        await self._assert_blocked(msg)

    async def test_addmonitor_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["-200"])

        await handlers.addmonitor(upd, ctx)
        await self._assert_blocked(msg)

    async def test_removemonitor_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["-200"])

        await handlers.removemonitor(upd, ctx)
        await self._assert_blocked(msg)

    async def test_listmonitors_blocked_on_free(self, db_path):
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.listmonitors(upd, ctx)
        await self._assert_blocked(msg)

    async def test_setalias_allowed_on_premium(self, db_path):
        insert_premium(db_path, chat_id=self.FREE_CHAT_ID)
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["-200", "downtown"])
        ctx.bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup"))

        await handlers.setalias(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT alias FROM hub_chats WHERE chat_id='-200'")
        row = cursor.fetchone()
        conn.close()
        assert row == ("downtown",)

    async def test_addmonitor_allowed_on_premium(self, db_path):
        insert_premium(db_path, chat_id=self.FREE_CHAT_ID)
        chat = make_chat(chat_id=int(self.FREE_CHAT_ID))
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["-200"])
        bot_member = MagicMock(status="administrator")
        ctx.bot.get_chat_member = AsyncMock(return_value=bot_member)
        ctx.bot.get_chat = AsyncMock(return_value=MagicMock(id=-200, type="supergroup", title="Downtown"))

        await handlers.addmonitor(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT is_monitored FROM hub_chats WHERE chat_id='-200'")
        row = cursor.fetchone()
        conn.close()
        assert row == (1,)

# ── is_premium() ────────────────────────────────────────────────────────────

class TestIsPremium:

    def test_no_row_is_not_premium(self, db_path):
        assert handlers.is_premium("-999") is False

    def test_free_type_is_not_premium(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, type) VALUES ('-100','FREE')")
        conn.commit()
        conn.close()
        assert handlers.is_premium("-100") is False

    def test_premium_with_future_end_date_is_premium(self, db_path):
        insert_premium(db_path, chat_id="-100", days=30)
        assert handlers.is_premium("-100") is True

    def test_premium_with_past_end_date_is_not_premium(self, db_path):
        insert_premium(db_path, chat_id="-100", days=-1)
        assert handlers.is_premium("-100") is False

    def test_premium_type_but_null_end_date_is_not_premium(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, type) VALUES ('-100','PRO')")
        conn.commit()
        conn.close()
        assert handlers.is_premium("-100") is False

# ── /setsub ──────────────────────────────────────────────────────────────────

class TestSetsub:

    OWNER_ID = 555

    async def test_non_owner_is_silently_ignored(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {self.OWNER_ID}):
            chat = make_chat()
            user = make_user(user_id=999)  # not the owner
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(args=["-100", "on", "30"])

            await owner.setsub(upd, ctx)

            msg.reply_text.assert_not_awaited()

    async def test_anonymous_sender_gets_an_explicit_message(self, db_path):
        """
        Posting anonymously (as the group/channel itself) substitutes a
        shared, non-personal user_id that can never match OWNER_USER_IDS -
        there's no way to verify it's really the owner. Unlike a regular
        non-owner (silently ignored, so as not to reveal this command
        exists), an anonymous sender gets told explicitly why nothing
        happened, since the real owner might be the one posting anonymously
        and would otherwise have no idea what went wrong.
        """
        with patch("subscription.OWNER_USER_IDS", {self.OWNER_ID}):
            chat = make_chat()
            user = make_user(user_id=1087968824)  # GROUP_ANONYMOUS_BOT_ID
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(args=["-100", "on", "30"])

            await owner.setsub(upd, ctx)

            msg.reply_text.assert_awaited_once()
            assert "anonymously" in msg.reply_text.call_args.args[0].lower()

    async def test_owner_can_turn_on(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {self.OWNER_ID}), \
             patch("subscription.sync_control_sheet_main", new_callable=AsyncMock):
            chat = make_chat(chat_type="private")
            user = make_user(user_id=self.OWNER_ID)
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(args=["-100", "on", "30"])
            ctx.bot.get_chat = AsyncMock(return_value=MagicMock(title="Some Group", username=None))

            await owner.setsub(upd, ctx)

            assert handlers.is_premium("-100") is True

    async def test_owner_can_turn_off(self, db_path):
        insert_premium(db_path, chat_id="-100")
        with patch("subscription.OWNER_USER_IDS", {self.OWNER_ID}), \
             patch("subscription.sync_control_sheet_main", new_callable=AsyncMock):
            chat = make_chat(chat_type="private")
            user = make_user(user_id=self.OWNER_ID)
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(args=["-100", "off"])
            ctx.bot.get_chat = AsyncMock(return_value=MagicMock(title="Some Group", username=None))

            await owner.setsub(upd, ctx)

            assert handlers.is_premium("-100") is False

    async def test_extending_active_subscription_stacks_not_resets(self, db_path):
        insert_premium(db_path, chat_id="-100", days=10)
        with patch("subscription.OWNER_USER_IDS", {self.OWNER_ID}), \
             patch("subscription.sync_control_sheet_main", new_callable=AsyncMock):
            chat = make_chat(chat_type="private")
            user = make_user(user_id=self.OWNER_ID)
            msg  = make_message(chat=chat)
            upd  = make_update(chat=chat, user=user, message=msg)
            ctx  = make_context(args=["-100", "on", "5"])
            ctx.bot.get_chat = AsyncMock(return_value=MagicMock(title="Some Group", username=None))

            await owner.setsub(upd, ctx)

            conn = sqlite3.connect(db_path)
            cursor = conn.cursor()
            cursor.execute("SELECT subs_date_end FROM all_groups WHERE chat_id='-100'")
            end_str = cursor.fetchone()[0]
            conn.close()
            from datetime import datetime
            end = datetime.strptime(end_str, "%Y-%m-%d %H:%M:%S")
            days_left = (end - datetime.now()).days
            assert days_left >= 14, "extending must stack on top of the existing 10 days, not reset to 5"

class TestPlanCommand:
    """/plan - shows Type/Due Date/Sheet for the current (or DM-selected) hub."""

    async def test_free_group(self, db_path):
        bot = make_bot()
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        await subscription.plan_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "FREE" in reply
        assert "unlimited" in reply

    async def test_pro_group_with_sheet(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET sheet_id='abc', sheet_name='MySheet' WHERE chat_id='-100123'")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        await subscription.plan_command(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "PRO" in reply
        assert "MySheet" in reply

class TestAllgroupsAllchannels:
    """Owner-only /allgroups (with -pro filter) and /allchannels, paginated 10 at a time."""

    async def test_lists_all_groups(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-1','Football','PRO','public')")
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-2','Basketball','FREE','private')")
        conn.commit()
        conn.close()

        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=[])

            await owner.allgroups_command(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "Football" in reply and "Basketball" in reply

    async def test_pro_filter_excludes_free(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-1','Football','PRO','public')")
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-2','Basketball','FREE','private')")
        conn.commit()
        conn.close()

        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["-pro"])

            await owner.allgroups_command(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "Football" in reply
            assert "Basketball" not in reply

    async def test_non_owner_is_silently_ignored(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=999)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=[])

            await owner.allgroups_command(upd, ctx)

            msg.reply_text.assert_not_awaited()

    async def test_anonymous_sender_gets_an_explicit_message(self, db_path):
        """Real inconsistency fixed: allgroups previously gave ZERO
        feedback to an anonymous owner - unlike setsub/lockbot/
        updatefeature, which already asked them to disable Remain
        Anonymous. Now unified via the shared require_owner helper."""
        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="supergroup")
            user = make_user(user_id=1087968824)  # GROUP_ANONYMOUS_BOT_ID
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=[])

            await owner.allgroups_command(upd, ctx)

            assert "anonymously" in msg.reply_text.call_args.args[0].lower()

    async def test_pagination_next_and_prev_buttons(self, db_path):
        conn = sqlite3.connect(db_path)
        for i in range(15):
            conn.execute(
                "INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES (?,?,?,?)",
                (f"-{i}", f"Group{i}", "FREE", "public"),
            )
        conn.commit()
        conn.close()

        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=[])

            await owner.allgroups_command(upd, ctx)
            keyboard = msg.reply_text.call_args.kwargs["reply_markup"]
            buttons = [b for row in keyboard.inline_keyboard for b in row]
            assert any(b.text == "Next ▶️" for b in buttons)
            assert not any(b.text == "◀️ Prev" for b in buttons)

            query = MagicMock()
            query.data = "allgroups_1"
            query.answer = AsyncMock()
            query.edit_message_text = AsyncMock()
            upd2 = MagicMock()
            upd2.callback_query = query
            upd2.effective_user = user

            await owner.allgroups_page_callback_handler(upd2, ctx)

            keyboard2 = query.edit_message_text.call_args.kwargs["reply_markup"]
            buttons2 = [b for row in keyboard2.inline_keyboard for b in row]
            assert any(b.text == "◀️ Prev" for b in buttons2)
            assert not any(b.text == "Next ▶️" for b in buttons2)

    async def test_lists_all_channels(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_channels (chat_id, chat_name, visibility) VALUES ('-1','News Channel','public')")
        conn.commit()
        conn.close()

        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=[])

            await owner.allchannels_command(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "News Channel" in reply
            assert "visible" in reply

class TestFeatureFlagsSync:
    """owner.set_feature_flag() and _push_control_sheet_botconfig() keep BOTCONFIG in sync."""

    async def test_set_feature_flag_updates_db_and_resyncs_botconfig(self, db_path):
        class FakeWorksheet:
            def __init__(self):
                self.updates = []
            async def get_all_values(self):
                return []
            async def update(self, cell_range, values):
                self.updates.append(values)
            async def batch_clear(self, ranges):
                pass

        class FakeSpreadsheet:
            def __init__(self):
                self.worksheets = {}
            async def worksheet(self, name):
                if name not in self.worksheets:
                    self.worksheets[name] = FakeWorksheet()
                return self.worksheets[name]

        fake_ss = FakeSpreadsheet()
        with patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            result = await owner.set_feature_flag("monitoring", "OWNER")

        assert result is True
        conn = sqlite3.connect(db_path)
        stored = conn.execute("SELECT min_tier FROM all_features WHERE feature_key='monitoring'").fetchone()
        assert stored == ("OWNER",)

        ws = fake_ss.worksheets["BOTCONFIG"]
        grid = ws.updates[0]
        assert grid[0] == ["FEATURE_KEY", "FEATURE", "FREE", "PRO", "OWNER", "DESCRIPTION"]
        monitoring_row = next(r for r in grid if r[0] == "monitoring")
        assert monitoring_row[2:5] == ["no", "no", "yes"]

    async def test_free_feature_shows_yes_for_all_three_tiers(self, db_path):
        class FakeWorksheet:
            def __init__(self):
                self.updates = []
            async def get_all_values(self):
                return []
            async def update(self, cell_range, values):
                self.updates.append(values)
            async def batch_clear(self, ranges):
                pass

        class FakeSpreadsheet:
            def __init__(self):
                self.worksheets = {}
            async def worksheet(self, name):
                if name not in self.worksheets:
                    self.worksheets[name] = FakeWorksheet()
                return self.worksheets[name]

        fake_ss = FakeSpreadsheet()
        with patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await owner._push_control_sheet_botconfig()

        ws = fake_ss.worksheets["BOTCONFIG"]
        grid = ws.updates[0]
        newevent_row = next(r for r in grid if r[0] == "newevent")
        assert newevent_row[2:5] == ["yes", "yes", "yes"]

class TestFeatureSnapshotGrandfathering:
    """
    An event locks in which rules applied to it (verification,
    add_extra_member) at the moment it was created (db.events.feature_snapshot).
    A later tier or all_features change never retroactively changes an
    event already in progress - only events created AFTER the change follow
    the new rules.
    """

    async def test_newevent_stores_current_tier_snapshot(self, db_path):
        owner.update_feature_flag("verification", "PRO", db_path=db_path)

        bot = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        msg.text = "/newevent Test"
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=["Test"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        snapshot = conn.execute("SELECT feature_snapshot FROM events").fetchone()[0]
        parsed = json.loads(snapshot)
        assert parsed["verification"] is False  # FREE by default, feature is PRO-gated

    async def test_old_event_keeps_old_rules_after_group_upgraded(self, db_path):
        """The exact reported scenario: create on FREE, upgrade to PRO, the
        already-existing event must still behave like a FREE event."""
        owner.update_feature_flag("verification", "PRO", db_path=db_path)

        bot = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        msg.text = "/newevent OldEvent"
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=["OldEvent"])
        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        event_id = conn.execute("SELECT event_id FROM events").fetchone()[0]

        insert_premium(db_path, chat_id="-100123")  # group upgraded to PRO

        keyboard = handlers.create_event_keyboard(
            event_id, 0, "👍", "❌", [], {}, verification_enabled=False,
        )
        close_btn = keyboard.inline_keyboard[2][0]
        assert "Save&Close" in close_btn.text
        assert close_btn.callback_data == f"directclose_{event_id}"

    async def test_new_event_gets_new_rules_after_upgrade(self, db_path):
        owner.update_feature_flag("verification", "PRO", db_path=db_path)
        insert_premium(db_path, chat_id="-100123")

        bot = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        msg.text = "/newevent NewEvent"
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=["NewEvent"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        snapshot = conn.execute("SELECT feature_snapshot FROM events").fetchone()[0]
        assert json.loads(snapshot)["verification"] is True

    async def test_directclose_click_closes_event_directly(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, feature_snapshot)
               VALUES ('ev1','-100123','1','Test','✅','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps({"verification": False, "add_extra_member": False}),),
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        user = make_user(user_id=9, username="admin")
        upd = make_callback_update("directclose_ev1", chat_id=-100123, user=user)
        ctx = make_context(bot=bot)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock), \
             patch("event_engine.sync_event_users_sheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 2

    async def test_manual_close_click_is_rejected_when_verification_disabled(self, db_path):
        """Defense in depth: even a manually-crafted close_ callback must not
        work when this event's own snapshot has verification disabled."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, feature_snapshot)
               VALUES ('ev1','-100123','1','Test','✅','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps({"verification": False, "add_extra_member": False}),),
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        user = make_user(user_id=9, username="admin")
        upd = make_callback_update("close_ev1", chat_id=-100123, user=user)
        ctx = make_context(bot=bot)

        await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 0

    async def test_null_snapshot_defaults_to_everything_enabled(self, db_path):
        """Events created before feature_snapshot existed have NULL there -
        must behave exactly as they always did (everything enabled)."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, feature_snapshot)
               VALUES ('ev1','-100123','1','Test','✅','❌',0,'[]','[]','{}','[]',NULL)"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        user = make_user(user_id=9, username="admin")
        upd = make_callback_update("close_ev1", chat_id=-100123, user=user)  # old-style close still works
        ctx = make_context(bot=bot)

        await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 1  # transitioned into verification, as it always did

class TestUpdateFeature:
    """/updatefeature - replaces /updatefeaturelevel. limit_count is a
    single value that only ever applies while a chat is exactly AT the
    feature's min_tier; any tier above is unlimited by construction, so
    there's no way to configure an "inversion" anymore (the old
    per-tier-limits warning this used to test doesn't apply)."""

    async def test_no_flags_at_all_warns_and_changes_nothing(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["shareevent"])

            await owner.updatefeature(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "No changes given" in reply
            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key='shareevent'").fetchone()
            assert row == ("FREE", 3), "nothing should have changed from the seed default"

    async def test_limit_only_tier_unchanged_keeps_existing_limit(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["shareevent", "-minlevel", "free"])

            await owner.updatefeature(upd, ctx)

            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key='shareevent'").fetchone()
            assert row == ("FREE", 3), "limit must be untouched when the tier didn't actually change"

    async def test_tier_change_without_limit_resets_it_to_unlimited(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["shareevent", "-minlevel", "pro"])

            await owner.updatefeature(upd, ctx)

            reply = msg.reply_text.call_args.args[0]
            assert "reset to unlimited" in reply
            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key='shareevent'").fetchone()
            assert row == ("PRO", None)

    async def test_limit_0_clears_an_existing_limit(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["shareevent", "-limit", "0"])

            await owner.updatefeature(upd, ctx)

            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key='shareevent'").fetchone()
            assert row == ("FREE", None)

    async def test_both_flags_together_in_one_call(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("sheets.CONTROL_SHEET_ID", "fake"), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["shareevent", "-minlevel", "owner", "-limit", "7"])

            await owner.updatefeature(upd, ctx)

            conn = sqlite3.connect(db_path)
            row = conn.execute("SELECT min_tier, limit_count FROM all_features WHERE feature_key='shareevent'").fetchone()
            assert row == ("OWNER", 7)

    async def test_unknown_feature_key(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}):
            bot = make_bot()
            chat = make_chat(chat_id=-999, chat_type="private")
            user = make_user(user_id=555)
            msg = make_message(chat=chat)
            upd = make_update(chat=chat, user=user, message=msg)
            ctx = make_context(bot=bot, args=["notarealfeature", "-limit", "5"])

            await owner.updatefeature(upd, ctx)

            assert "Unknown feature" in msg.reply_text.call_args.args[0]

class TestSetsheet:
    """Previously had zero test coverage despite real logic: PRO gating,
    admin gating, and the edit-access probe added recently."""

    class _FakeCell:
        def __init__(self, value):
            self.value = value

    class _FakeWorksheet:
        async def acell(self, ref):
            return TestSetsheet._FakeCell("v")
        async def update_acell(self, ref, val):
            pass

    class _FakeSpreadsheet:
        def __init__(self, title="MySheet"):
            self.title = title
        @property
        async def sheet1(self):
            return TestSetsheet._FakeWorksheet()

    async def test_free_hub_is_rejected(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["abc"])
        ctx.user_data["selected_hub_chat_id"] = "-100123"

        await subscription.setsheet(upd, ctx)

        assert "PRO" in msg.reply_text.call_args.args[0]

    async def test_no_args_shows_syntax(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])
        ctx.user_data["selected_hub_chat_id"] = "-100123"

        await subscription.setsheet(upd, ctx)

        assert "Syntax" in msg.reply_text.call_args.args[0]

    async def test_pro_hub_with_edit_access_binds_successfully(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["abc123sheetid"])
        ctx.user_data["selected_hub_chat_id"] = "-100123"

        with patch("subscription.open_spreadsheet", new_callable=AsyncMock, return_value=self._FakeSpreadsheet()), \
             patch("subscription._push_control_sheet_main", new_callable=AsyncMock):
            await subscription.setsheet(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "MySheet" in reply
        assert "warning" not in reply.lower() and "Editor" not in reply

    async def test_non_admin_is_rejected(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["abc"])
        ctx.user_data["selected_hub_chat_id"] = "-100123"

        await subscription.setsheet(upd, ctx)

        assert "admin" in msg.reply_text.call_args.args[0].lower()

class TestRequirePremium:
    """Previously had zero direct test coverage (only exercised indirectly
    through the commands that call it)."""

    async def test_premium_chat_passes_silently(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)

        result = await subscription.require_premium(upd, "Test Feature")

        assert result is True
        assert not msg.reply_text.called

    async def test_free_chat_is_blocked_with_feature_label(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)

        result = await subscription.require_premium(upd, "Test Feature")

        assert result is False
        assert "Test Feature" in msg.reply_text.call_args.args[0]

    async def test_works_from_a_callback_query_update(self, db_path):
        """Real gap fixed: update.message is None on a callback-query-
        triggered Update in PTB - the message to reply against is
        update.callback_query.message instead. Needed for /stats'
        period-switching buttons (and any future button-based premium
        check) to not crash with AttributeError on a free hub."""
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        query_message = make_message(chat=chat)
        upd = MagicMock()
        upd.message = None
        upd.callback_query = MagicMock(message=query_message)
        upd.effective_chat = chat
        upd.effective_user = user

        result = await subscription.require_premium(upd, "Test Feature")

        assert result is False
        assert "Test Feature" in query_message.reply_text.call_args.args[0]

class TestAllchannelsPageCallback:
    """Previously had zero test coverage."""

    async def test_shows_a_page_of_channels(self, db_path):
        conn = sqlite3.connect(db_path)
        for i in range(15):
            conn.execute(
                "INSERT INTO all_channels (chat_id, chat_name, visibility) VALUES (?,?,'private')",
                (str(-i - 1), f"Chan{i}"),
            )
        conn.commit()
        conn.close()

        with patch("subscription.OWNER_USER_IDS", {555}):
            query = MagicMock()
            query.data = "allchannels_1"
            query.answer = AsyncMock()
            query.edit_message_text = AsyncMock()
            upd = MagicMock()
            upd.callback_query = query
            upd.effective_user = make_user(user_id=555)
            ctx = make_context(bot=make_bot())

            await owner.allchannels_page_callback_handler(upd, ctx)

            assert query.edit_message_text.called

    async def test_non_owner_is_silently_ignored(self, db_path):
        with patch("subscription.OWNER_USER_IDS", {555}):
            query = MagicMock()
            query.data = "allchannels_0"
            query.answer = AsyncMock()
            query.edit_message_text = AsyncMock()
            upd = MagicMock()
            upd.callback_query = query
            upd.effective_user = make_user(user_id=999)
            ctx = make_context(bot=make_bot())

            await owner.allchannels_page_callback_handler(upd, ctx)

            assert not query.edit_message_text.called

class TestDeduplicatedProTierChecks:
    """Fixes from the errors/warnings audit: setsheet and refreshusersall
    previously hand-rolled their own is_premium() check with a duplicated
    message, instead of reusing the centralized require_premium() already
    used by aliases.py/monitors.py. Now both go through it."""

    async def test_setsheet_free_tier_uses_require_premium(self, db_path):
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["sheetid123"])
        ctx.user_data["selected_hub_chat_id"] = "-1"

        # Isolate what this test actually verifies (setsheet's OWN
        # require_premium usage for Sheets binding) from the unrelated
        # dm_access gate that now ALSO applies since setsheet became
        # DM-only - a real FREE hub genuinely lacks both, but this test
        # is specifically about the Sheets-binding check.
        with patch("subscription.has_feature", return_value=True):
            await subscription.setsheet(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "PRO" in text
        assert "Google Sheets binding" in text

    async def test_refreshusersall_free_tier_uses_require_premium(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await users_cmds.refresh_all_chats(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "PRO" in text
        assert "monitor add" in text

    async def test_refreshusersall_failed_line_shows_real_error_reason(self, db_path):
        """Real gap fixed: the 'Failed' line used to show only the chat
        name, hiding WHY it failed entirely - undiagnosable from the
        bot's own reply (this was the exact scenario reported: two
        monitored chats failing with no visible reason)."""
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO hub_chats (chat_id, owner_chat_id, chat_type, chat_name, is_monitored) "
            "VALUES ('-200', '-100123', 'group', 'Monitored Group', 1)"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Hub"))
        bot.get_chat_administrators = AsyncMock(return_value=[])
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        # sync_users_sheet is the one call in the loop NOT wrapped in its
        # own inner try/except (only open_spreadsheet's OAuth call, which
        # it calls internally, is unprotected) - simulate that exact
        # failure mode reaching the outer handler.
        with patch("users.sync_users_sheet", new_callable=AsyncMock,
                   side_effect=Exception("invalid_grant: Invalid grant: account not found")):
            await users_cmds.refresh_all_chats(upd, ctx)

        final_call = msg.reply_text.call_args_list[-1]
        text = final_call.args[0] if final_call.args else final_call.kwargs.get("text", "")
        # edit_message_text may be used instead for the final report - check both
        if not text:
            text = ctx.bot.edit_message_text.call_args.kwargs.get("text", "") if ctx.bot.edit_message_text.called else ""
        assert "Failed" in text
        assert "invalid_grant" in text or "account not found" in text

class TestEnrichedFeatureFlagsDescriptions:
    """newevent/editevent/user_management's all_features.description were
    noticeably thinner than what /help already documents for the same
    commands - enriched to match (e.g. newevent's description now
    mentions -gi/-ni/-d, not just a generic one-liner)."""

    def test_newevent_description_mentions_icon_flags(self, db_path):
        rows = {r[0]: r for r in db.get_all_features(db_path=db_path)}
        assert "-gi" in rows["newevent"][4] or "goingicon" in rows["newevent"][4]

    def test_user_management_description_lists_individual_commands(self, db_path):
        rows = {r[0]: r for r in db.get_all_features(db_path=db_path)}
        desc = rows["user_management"][4]
        assert "/adduser" in desc
        assert "/notify" in desc

class TestSetsubRejectsChannelTargets:
    """Real bug found and fixed: /setsub already fetched the live chat
    object (for chat_name display) but completely ignored chat_obj.type,
    blindly inserting ANY target chat_id into all_groups even if it was
    actually a channel - creating a spurious, wrong all_groups row
    (showing up in the Control Sheet's Groups tab instead of Channels).
    Channels don't have an independent subscription concept in this
    system (all_channels' schema has no type/subscription columns at
    all, matching how child groups also never get independent
    subscriptions) - so /setsub against a channel target is now
    explicitly rejected instead of silently creating a wrong row."""

    async def test_channel_target_rejected_no_wrong_row_created(self, db_path):
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="channel", title="My Channel", username=None))
        chat = make_chat(chat_id=-1, chat_type="private")
        owner_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner_user, message=msg)
        ctx = make_context(bot=bot, args=["-500", "on", "30"])

        with patch("subscription.OWNER_USER_IDS", [1]):
            await owner.setsub(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "is a channel, not a group" in text

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT * FROM all_groups WHERE chat_id='-500'").fetchone()
        assert row is None

    async def test_real_group_target_still_works(self, db_path):
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Real Group", username=None))
        chat = make_chat(chat_id=-1, chat_type="private")
        owner_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner_user, message=msg)
        ctx = make_context(bot=bot, args=["-600", "on", "30"])

        with patch("subscription.OWNER_USER_IDS", [1]), \
             patch("subscription._push_control_sheet_main", new_callable=AsyncMock):
            await owner.setsub(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Subscription *on*" in text

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT chat_id, type FROM all_groups WHERE chat_id='-600'").fetchone()
        assert row == ("-600", "PRO")

    async def test_get_chat_failure_falls_back_to_treating_as_group(self, db_path):
        """If get_chat itself fails (e.g. bot isn't in that chat), we
        can't determine channel-vs-group at all - falls back to the
        pre-existing behavior (treat as group) rather than blocking a
        legitimate group subscription just because the name lookup
        failed for some unrelated reason."""
        bot = make_bot()
        bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))
        chat = make_chat(chat_id=-1, chat_type="private")
        owner_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner_user, message=msg)
        ctx = make_context(bot=bot, args=["-700", "on", "30"])

        with patch("subscription.OWNER_USER_IDS", [1]), \
             patch("subscription._push_control_sheet_main", new_callable=AsyncMock):
            await owner.setsub(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "is a channel, not a group" not in text
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT chat_id FROM all_groups WHERE chat_id='-700'").fetchone()
        assert row is not None

class TestShowtableCommand:
    """New /showtable command - owner-only, DM-only diagnostic that
    dumps SELECT * FROM <table_name> into a named tab of the Control
    Sheet. table_name is checked against sqlite_master's real table
    list before ever touching a raw SQL string - this IS the actual
    SQL-injection safety boundary here, not optional hardening."""

    class _FakeWorksheet:
        def __init__(self, title):
            self.title = title
            self.updates = []
            self.cleared = []

        async def get_all_values(self):
            return [["old", "data"]]

        async def update(self, ref, grid):
            self.updates.append((ref, grid))

        async def batch_clear(self, ranges):
            self.cleared.append(ranges)

    class _FakeSpreadsheet:
        def __init__(self, tabs):
            self._tabs = {t.title: t for t in tabs}

        async def worksheets(self):
            return list(self._tabs.values())

        async def worksheet(self, name):
            return self._tabs[name]

    async def test_non_owner_gets_silence(self, db_path):
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=999)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events", "Events"])

        with patch("subscription.OWNER_USER_IDS", {555}):
            await owner.showtable(upd, ctx)

        assert not msg.reply_text.called

    async def test_owner_from_group_gets_dm_only_error(self, db_path):
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events", "Events"])

        with patch("subscription.OWNER_USER_IDS", {555}):
            await owner.showtable(upd, ctx)

        assert "only works in a DM" in msg.reply_text.call_args.args[0]

    async def test_missing_arguments_shows_syntax(self, db_path):
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events"])  # only one arg, needs two

        with patch("subscription.OWNER_USER_IDS", {555}):
            await owner.showtable(upd, ctx)

        assert "Syntax" in msg.reply_text.call_args.args[0]

    async def test_unknown_table_name_is_rejected(self, db_path):
        """The core safety boundary: an arbitrary/malicious table_name
        must never reach the raw SQL string."""
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events; DROP TABLE events--", "Events"])

        with patch("subscription.OWNER_USER_IDS", {555}):
            await owner.showtable(upd, ctx)

        assert "No such table" in msg.reply_text.call_args.args[0]
        # The events table must still exist - nothing was executed
        conn = sqlite3.connect(db_path)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "events" in tables

    async def test_unknown_sheet_tab_gives_warning(self, db_path):
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events", "NoSuchTab"])

        fake_ss = self._FakeSpreadsheet([self._FakeWorksheet("Events")])

        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("owner.CONTROL_SHEET_ID", "fake_sheet_id"), \
             patch("owner.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await owner.showtable(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "No tab named" in reply
        assert "NoSuchTab" in reply

    async def test_no_control_sheet_configured(self, db_path):
        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events", "Events"])

        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("owner.CONTROL_SHEET_ID", None):
            await owner.showtable(upd, ctx)

        assert "CONTROL_SHEET_ID" in msg.reply_text.call_args.args[0]

    async def test_successful_dump_writes_headers_and_rows(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=555)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["events", "Events"])

        events_tab = self._FakeWorksheet("Events")
        fake_ss = self._FakeSpreadsheet([events_tab])

        with patch("subscription.OWNER_USER_IDS", {555}), \
             patch("owner.CONTROL_SHEET_ID", "fake_sheet_id"), \
             patch("owner.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await owner.showtable(upd, ctx)

        assert len(events_tab.updates) == 1
        ref, grid = events_tab.updates[0]
        assert ref == "A1"
        assert "event_id" in grid[0]  # header row present
        assert any("ev1" in row for row in grid[1:])  # our inserted row present
        reply = msg.reply_text.call_args.args[0]
        assert "1 rows" in reply or "written" in reply.lower()

class TestLockbotCommand:
    """New /lockbot command - owner-only, flips the global lock flag
    that main.lock_gate reads before every command/callback. Follows
    the exact same gating pattern as /setsub: anonymous posters get a
    specific message, any other non-owner gets total silence (the
    command's existence isn't revealed to them)."""

    async def test_owner_can_lock(self, db_path):
        user = make_user(user_id=999)
        chat = make_chat(chat_id=1, chat_type="private")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["on"])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        import db
        assert db.is_bot_locked() is True
        assert "locked" in msg.reply_text.call_args.args[0].lower()

    async def test_owner_can_unlock(self, db_path):
        import db
        db.set_bot_locked(True)
        user = make_user(user_id=999)
        chat = make_chat(chat_id=1, chat_type="private")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["off"])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        assert db.is_bot_locked() is False
        assert "unlocked" in msg.reply_text.call_args.args[0].lower()

    async def test_non_owner_gets_silence(self, db_path):
        import db
        user = make_user(user_id=42)
        chat = make_chat(chat_id=-1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["on"])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        assert not msg.reply_text.called
        assert db.is_bot_locked() is False

    async def test_invalid_argument_shows_syntax(self, db_path):
        user = make_user(user_id=999)
        chat = make_chat(chat_id=1, chat_type="private")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["maybe"])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        assert "Syntax" in msg.reply_text.call_args.args[0]

    async def test_no_argument_shows_syntax(self, db_path):
        user = make_user(user_id=999)
        chat = make_chat(chat_id=1, chat_type="private")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        assert "Syntax" in msg.reply_text.call_args.args[0]

    async def test_owner_in_group_gets_dm_only_error(self, db_path):
        """Owner-check passes first (still silent for non-owners), but
        an OWNER calling from a group now gets an explicit DM-only
        error instead of proceeding."""
        user = make_user(user_id=999)
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["on"])

        with patch("subscription.OWNER_USER_IDS", {999}):
            await owner.lockbot(upd, ctx)

        import db
        assert db.is_bot_locked() is False
        assert "only works in a DM" in msg.reply_text.call_args.args[0]
