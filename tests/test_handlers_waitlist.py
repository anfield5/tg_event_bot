"""
Handler tests: Waitlist, capacity limits, guests and promotion.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


class TestButtonHandlerCapacityAndPromotion:
    """Capacity check + Standby redirect + FIFO auto-promotion on Going/Not
    Going clicks, in the main hub, driven straight through button_handler."""

    async def _click(self, db_path, action, chat_id, user_id, username):
        query = _make_fake_button_query(f"{action}_ev1", chat_id, user_id, username)
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()
        ctx.bot.edit_message_text = AsyncMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        def _discard_task(coro):
            # Same fix as make_context()'s own create_task - close the
            # coroutine instead of leaving it dangling, or Python emits
            # "coroutine was never awaited" (often misattributed to
            # whichever unrelated test happens to be running when the
            # garbage collector eventually gets to it).
            coro.close()
            return MagicMock()

        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)
        return query, ctx

    async def test_going_click_over_capacity_joins_waitlist_not_going(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,'[]')""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.commit()
        conn.close()

        query, ctx = await self._click(db_path, "going", "-100", 4, "dave")

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT going_data, waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert "dave" not in row[0]
        waitlist = json.loads(row[1])
        assert len(waitlist) == 1 and waitlist[0]["username"] == "dave"
        assert "Waitlist" in query.answer.call_args.kwargs.get("text", "")
        from tests.helpers import sqlite_has_json1
        if sqlite_has_json1():
            joined = conn.execute("SELECT waitlist_joined FROM events WHERE event_id='ev1'").fetchone()[0]
            assert joined == 1, "the real click handler's waitlist join must be counted"

    async def test_notgoing_click_promotes_oldest_waitlist_entry(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,?)""",
            (
                json.dumps(["alice (1)", "bob (2)"]),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "dave", "user_id": "4", "timestamp": "2026-01-01 00:00:00"}]),
            ),
        )
        conn.commit()
        conn.close()

        query, ctx = await self._click(db_path, "notgoing", "-100", 2, "bob")

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='dave'"
        ).fetchone()
        assert row == ("going",)
        waitlist_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(waitlist_row[0]) == []
        joined = conn.execute("SELECT waitlist_joined FROM events WHERE event_id='ev1'").fetchone()[0]
        assert joined == 0, "a promotion is not a join - the counter only grows when someone JOINS"
        ctx.bot.send_message.assert_awaited_once()
        assert "moved from the Waitlist to Going" in ctx.bot.send_message.call_args.kwargs["text"]

    async def test_notgoing_click_with_empty_waitlist_sends_no_announcement(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',5,'[]')""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()
        conn.close()

        query, ctx = await self._click(db_path, "notgoing", "-100", 1, "alice")
        ctx.bot.send_message.assert_not_awaited()

    async def test_going_click_under_capacity_is_unaffected(self, db_path):
        """No total_limit set at all - going works exactly as before, no waitlist involved."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        query, ctx = await self._click(db_path, "going", "-100", 1, "alice")

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        assert row == ("going",)
        waitlist_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(waitlist_row[0]) == []

class TestWaitlistCommand:
    async def test_from_main_hub_shows_everyone_with_from_label(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps([
                {"chat_id": "-100", "chat_name": None, "username": "dave", "user_id": "4", "timestamp": "t"},
                {"chat_id": "-200", "chat_name": None, "username": "erin", "user_id": "5", "timestamp": "t"},
            ]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','childgroup')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot)

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "dave" in text and "erin" in text
        assert "from" in text

    async def test_from_child_chat_shows_only_local_entries(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps([
                {"chat_id": "-100", "chat_name": None, "username": "dave", "user_id": "4", "timestamp": "t"},
                {"chat_id": "-200", "chat_name": None, "username": "erin", "user_id": "5", "timestamp": "t"},
            ]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','childgroup')")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-200, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot)

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "erin" in text
        assert "dave" not in text

    async def test_empty_waitlist_says_so(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot)

        await handlers.waitlist_command(upd, ctx)

        assert "empty" in msg.reply_text.call_args.args[0].lower()

    async def test_no_event_at_all(self, db_path):
        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot)

        await handlers.waitlist_command(upd, ctx)

        assert "No event found" in msg.reply_text.call_args.args[0]

class TestShareeventCapacityBlock:
    async def test_blocked_when_event_is_at_total_limit(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2)""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','childgroup')")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["childgroup"])

        await handlers.shareevent(upd, ctx)

        assert "already at its" in bot.send_message.call_args.kwargs.get("text", "")
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM event_shares WHERE event_id='ev1'").fetchone()[0] == 0

    async def test_not_blocked_when_under_capacity(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',10)""",
            (json.dumps(["alice (1)"]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','childgroup')")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["childgroup"])

        with patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM event_shares WHERE event_id='ev1'").fetchone()[0] == 1

class TestCreateEventKeyboardStandby:
    """create_event_keyboard's is_full parameter (Going -> Standby label)."""

    def test_is_full_changes_going_to_standby(self):
        kb = handlers.create_event_keyboard("ev1", 0, "👍", "❌", is_full=True)
        flat = [b for row in kb.inline_keyboard for b in row]
        going_btn = next(b for b in flat if b.callback_data == "going_ev1")
        assert "Standby" in going_btn.text
        assert "Going" not in going_btn.text

    def test_not_full_keeps_going_label(self):
        kb = handlers.create_event_keyboard("ev1", 0, "👍", "❌", is_full=False)
        flat = [b for row in kb.inline_keyboard for b in row]
        going_btn = next(b for b in flat if b.callback_data == "going_ev1")
        assert "Going" in going_btn.text
        assert "Standby" not in going_btn.text

class TestNeweventEditeventLimitFlag:
    """-limit N's own number/gating/syntax on newevent AND editevent
    (including basic -limit+-wl combinations for visibility-value
    coverage). Waitlist visibility itself is a separate -wl flag since
    the -w/-wl redesign (see TestValidateWaitlistVisibilityFlagHelper
    for its own dedicated gating tests). Distinct from
    TestEditeventVisibilityAndLimitChanges below, which specifically
    covers editevent's promotion-from-Waitlist logic when the limit is
    raised with people already queued - not covered here."""

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            yield

    # ---- newevent ----

    async def test_newevent_limit_visible_on_pro_hub(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "20", "-wl", "visible"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT total_limit, waitlist_visibility FROM events WHERE name='Party'").fetchone()
        assert row == (20, "visible")

    async def test_newevent_limit_onlycount_on_pro_hub(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "22", "-wl", "onlycount"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT total_limit, waitlist_visibility FROM events WHERE name='Party'").fetchone()
        assert row == (22, "onlycount")

    async def test_newevent_limit_hidden_on_pro_hub(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "30", "-wl", "hidden"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT total_limit, waitlist_visibility FROM events WHERE name='Party'").fetchone()
        assert row == (30, "hidden")

    async def test_newevent_limit_without_visibility_defaults_hidden(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "40"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT total_limit, waitlist_visibility FROM events WHERE name='Party'").fetchone()
        assert row == (40, "hidden")

    async def test_newevent_limit_rejected_on_free_hub(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "10"])

        await handlers.newevent(upd, ctx)

        assert "higher tier" in msg.reply_text.call_args.args[0]
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM events WHERE name='Party'").fetchone()[0] == 0

    async def test_newevent_without_limit_flag_works_on_free_hub(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT name, total_limit FROM events WHERE name='Party'").fetchone()
        assert row == ("Party", None)

    async def test_newevent_zero_limit_rejected(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-limit", "0"])

        await handlers.newevent(upd, ctx)

        assert "Invalid" in msg.reply_text.call_args.args[0]
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM events WHERE name='Party'").fetchone()[0] == 0

    async def test_newevent_visible_alone_without_limit_becomes_part_of_name(self, db_path):
        """No -limit at all means 'visible' is just plain text, not a
        flag value - the ambiguity-avoidance edge case."""
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["visible", "Party"])

        await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT name FROM events").fetchone()
        assert row == ("visible Party",)

    # ---- editevent ----

    async def test_editevent_limit_visible_on_pro_hub(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-limit", "25", "-wl", "visible"])

        await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT total_limit, waitlist_visibility FROM events WHERE event_id='ev1'").fetchone()
        assert row == (25, "visible")

    async def test_editevent_limit_rejected_on_free_hub(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-limit", "5"])

        await handlers.editevent(upd, ctx)

        assert "higher tier" in msg.reply_text.call_args.args[0]
        row = conn.execute("SELECT total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row == (None,)

    async def test_editevent_invalid_limit_value_rejected(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-limit", "0"])

        await handlers.editevent(upd, ctx)

        assert "Invalid" in msg.reply_text.call_args.args[0]

    async def test_editevent_without_limit_flag_unaffected_by_gate(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Old','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["NewName"])

        await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT name FROM events WHERE event_id='ev1'").fetchone()
        assert row == ("NewName",)

# ── Waitlist rendering: visible/hidden/onlycount (v3.24.0) ────────────────────

class TestWaitlistVisibilityRendering:
    """update_all_shared_views' Waitlist section across all 3 visibility
    modes, in both the main hub's own post and a child chat's post."""

    def _setup(self, db_path, visibility, waitlist_entries):
        insert_event(db_path, event_id="ev1", chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE events SET total_limit = 5, waitlist_data = ?, waitlist_visibility = ? WHERE event_id = 'ev1'",
            (json.dumps(waitlist_entries), visibility),
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')"
        )
        conn.commit()
        conn.close()

    def _entries(self):
        return [
            {"chat_id": "-100123", "chat_name": None, "username": "dave", "user_id": "4", "timestamp": "t"},
            {"chat_id": "-200", "chat_name": None, "username": "erin", "user_id": "5", "timestamp": "t"},
        ]

    async def test_visible_main_post_shows_everyone_with_from_label(self, db_path):
        self._setup(db_path, "visible", self._entries())
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        main_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == int("-100123"))
        text = main_call.kwargs.get("text", "")
        assert "dave" in text and "erin" in text
        assert "from Child Group" in text

    async def test_visible_child_post_shows_only_local_entries(self, db_path):
        self._setup(db_path, "visible", self._entries())
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == int("-200"))
        text = child_call.kwargs.get("text", "")
        assert "erin" in text
        assert "dave" not in text

    async def test_onlycount_shows_total_no_names_everywhere(self, db_path):
        self._setup(db_path, "onlycount", self._entries())
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        for call in bot.edit_message_text.call_args_list:
            text = call.kwargs.get("text", "")
            wl_lines = [l for l in text.split("\n") if "Waitlist" in l]
            assert wl_lines == ["*Waitlist:* 2"]
            assert "dave" not in text and "erin" not in text

    async def test_hidden_shows_nothing_anywhere(self, db_path):
        self._setup(db_path, "hidden", self._entries())
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        for call in bot.edit_message_text.call_args_list:
            text = call.kwargs.get("text", "")
            assert "Waitlist" not in text

    async def test_visible_with_empty_waitlist_shows_zero(self, db_path):
        self._setup(db_path, "visible", [])
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        main_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == int("-100123"))
        text = main_call.kwargs.get("text", "")
        assert "*Waitlist* \\(0\\):" in text

class TestEditeventLimitRejectsBelowHeadcount:
    """editevent -limit N must reject N if it's below the event's current
    combined headcount (main + every share), leaving the old limit intact."""

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            yield

    async def test_lowering_below_current_going_count_is_rejected(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,?,'[]','{}','[]',5)""",
            (json.dumps(["alice (1)", "bob (2)", "carol (3)"]),),
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-limit", "2"])  # below the 3 currently going

        await handlers.editevent(upd, ctx)

        assert "left unchanged" in msg.reply_text.call_args.args[0]
        row = conn.execute("SELECT total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row == (5,)  # unchanged

    async def test_lowering_to_exactly_current_headcount_is_allowed(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,?,'[]','{}','[]',5)""",
            (json.dumps(["alice (1)", "bob (2)", "carol (3)"]),),
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-limit", "3"])  # exactly the current headcount

        await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row == (3,)

class TestEditeventLimitRaisePromotesFromWaitlist:
    """editevent -limit N, when N is raised, promotes FIFO from the
    event-wide waitlist (oldest first) until either the waitlist empties
    or headcount reaches the new limit - into the correct chat each time."""

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            yield

    def _setup(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,?,'[]','{}','[]',2,?)""",
            (
                json.dumps(["alice (1)", "bob (2)"]),
                json.dumps([
                    {"chat_id": "-100123", "chat_name": None, "username": "dave", "user_id": "4", "timestamp": "2026-01-01 00:00:00"},
                    {"chat_id": "-200", "chat_name": None, "username": "erin", "user_id": "5", "timestamp": "2026-01-01 00:00:01"},
                ]),
            ),
        )
        conn.commit()
        conn.close()

    async def test_raising_limit_promotes_fifo_across_chats(self, db_path):
        self._setup(db_path)
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=make_bot(), args=["-limit", "4"])

        bot = make_bot()
        ctx = make_context(bot=bot, args=["-limit", "4"])
        upd = make_update(chat=chat, message=msg)
        await handlers.editevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT total_limit, waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert row[0] == 4
        dave_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100123' AND username='dave'"
        ).fetchone()
        assert dave_row == ("going",)
        assert json.loads(row[1]) == []
        child_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND user_id='5'"
        ).fetchone()
        assert child_row == ("going",)
        assert bot.send_message.call_count == 2

    async def test_raising_limit_by_only_one_slot_promotes_only_the_oldest(self, db_path):
        self._setup(db_path)
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        bot = make_bot()
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=["-limit", "3"])  # only 1 extra slot

        await handlers.editevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        waitlist = json.loads(row[0])
        dave_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100123' AND username='dave'"
        ).fetchone()
        assert dave_row == ("going",)  # dave was oldest, promoted
        assert len(waitlist) == 1 and waitlist[0]["username"] == "erin"  # erin still waiting
        assert bot.send_message.call_count == 1

    async def test_raising_limit_with_empty_waitlist_sends_no_announcement(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]',2)"""
        )
        conn.commit()
        conn.close()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        bot = make_bot()
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot, args=["-limit", "10"])

        await handlers.editevent(upd, ctx)

        assert bot.send_message.call_count == 0

class TestStandbyClickIsIdempotent:
    """Clicking Going/Standby repeatedly while at capacity must add the
    person to the Waitlist exactly once, not once per click."""

    async def _click(self, db_path, action, chat_id, user_id, username):
        query = _make_fake_button_query(f"{action}_ev1", chat_id, user_id, username)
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
        return query, ctx

    async def test_repeated_clicks_in_main_group_add_exactly_once(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,'[]')""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.commit()
        conn.close()

        for _ in range(3):
            await self._click(db_path, "going", "-100", 4, "dave")

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        waitlist = json.loads(row[0])
        assert len(waitlist) == 1
        assert waitlist[0]["username"] == "dave"

    async def test_repeated_clicks_in_child_chat_add_exactly_once(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,'[]')""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.commit()
        conn.close()

        for _ in range(3):
            await self._click(db_path, "going", "-200", 7, "frank")

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        waitlist = json.loads(row[0])
        assert len(waitlist) == 1
        assert waitlist[0]["username"] == "frank"

class TestChildChatWaitlistPersistenceBug:
    """Regression test for a real bug found during manual debugging: the
    child-chat branch of button_handler commits and returns early via its
    own code path, entirely bypassing the shared final UPDATE that used to
    be the only place waitlist_data got persisted - meaning every waitlist
    add/promotion for a CHILD chat was silently lost on commit, and every
    promotion announcement was silently skipped. Fixed by persisting
    waitlist_data and sending the announcement directly in the child
    branch's own early-return path."""

    async def _click(self, action, chat_id, user_id, username):
        query = _make_fake_button_query(f"{action}_ev1", chat_id, user_id, username)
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
        return query, ctx

    async def test_child_chat_going_click_at_capacity_persists_to_db(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,'[]')""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')"
        )
        conn.commit()

        await self._click("going", "-200", 7, "frank")

        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        waitlist = json.loads(row[0])
        assert len(waitlist) == 1
        assert waitlist[0]["username"] == "frank"
        assert waitlist[0]["chat_id"] == "-200"

    async def test_child_chat_promotion_persists_and_announces(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',1,'[]')"""
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')"
        )
        conn.commit()

        await self._click("going", "-200", 10, "george")
        await self._click("going", "-200", 11, "harry")
        _, ctx = await self._click("notgoing", "-200", 10, "george")

        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(row[0]) == []
        harry_status = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND user_id='11'"
        ).fetchone()
        assert harry_status == ("going",)
        ctx.bot.send_message.assert_awaited_once()
        assert "moved from the Waitlist to Going" in ctx.bot.send_message.call_args.kwargs["text"]

class TestAddGuestGoesToWaitlist:
    """Add Guest at capacity creates a real waitlist entry (is_guest=True)
    for the clicking person, instead of just being blocked - each click
    queues one more slot (no dedup, unlike person entries). When a slot
    frees up, promoting a guest entry increments the OWNER's guest counter
    (main hub counters, or child chat's event_users.guests) rather than
    adding a new person to going. If the owner is no longer going by the
    time a slot frees up, the stale entry is discarded without consuming
    the freed slot, and the next waitlist entry is tried instead."""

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
        return query, ctx

    async def test_add_guest_in_main_group_at_capacity_creates_waitlist_entry(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2)""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.commit()

        query, ctx = await self._click("add", "-100", 1, "alice")

        assert query.answer.call_args.kwargs.get("show_alert") is True
        row = conn.execute("SELECT counters_data, waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(row[0]) == {}
        waitlist = json.loads(row[1])
        assert len(waitlist) == 1
        assert waitlist[0]["username"] == "alice"
        assert waitlist[0]["is_guest"] is True

    async def test_add_guest_in_child_chat_at_capacity_creates_waitlist_entry(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',1)"""
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','5','erin','going',0)")
        conn.commit()

        query, ctx = await self._click("add", "-200", 5, "erin")

        assert query.answer.call_args.kwargs.get("show_alert") is True
        row = conn.execute("SELECT guests, event_id FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND user_id='5'").fetchone()
        assert row[0] == 0
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        waitlist = json.loads(wl_row[0])
        assert len(waitlist) == 1 and waitlist[0]["username"] == "erin" and waitlist[0]["is_guest"] is True

    async def test_add_guest_still_works_under_capacity(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',10)""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()

        await self._click("add", "-100", 1, "alice")

        row = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        assert row == (1,)
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(wl_row[0]) == []

    async def test_guest_slot_promoted_when_a_spot_frees_up(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2)""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.commit()

        await self._click("add", "-100", 1, "alice")  # queues a guest slot for alice
        _, ctx = await self._click("notgoing", "-100", 2, "bob")  # frees a slot

        row = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        assert row == (1,)
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(wl_row[0]) == []
        assert "guest for" in ctx.bot.send_message.call_args.kwargs["text"]

    async def test_stale_guest_slot_discarded_when_owner_leaves(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',3,?)""",
            (
                json.dumps(["alice (1)", "bob (2)", "carol (3)"]),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "alice", "user_id": "1", "timestamp": "t", "is_guest": True}]),
            ),
        )
        conn.commit()

        # alice herself leaves - her own queued guest slot has nothing to
        # attach to anymore and must be discarded, not promoted
        _, ctx = await self._click("notgoing", "-100", 1, "alice")

        row = conn.execute(
            "SELECT status, guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        assert row == ("notgoing", 0)
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(wl_row[0]) == []
        assert ctx.bot.send_message.call_args is None

class TestDropGuestTriggersWaitlistPromotion:
    """Decrementing a guest count (Drop button, callback_data 'sub_') also
    frees a capacity slot, same as someone clicking Not Going - anyone
    waiting for that chat should be automatically promoted."""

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
        return query, ctx

    async def test_sub_guest_in_main_group_promotes_waiting_person(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]',?,'[]',3,?)""",
            (
                json.dumps(["alice (1)"]),
                json.dumps({"alice": 2}),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t"}]),
            ),
        )
        conn.commit()

        _, ctx = await self._click("sub", "-100", 1, "alice")

        alice_row = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        carol_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='carol'"
        ).fetchone()
        assert alice_row == (1,)
        assert carol_row == ("going",)
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(wl_row[0]) == []
        assert "moved from the Waitlist to Going" in ctx.bot.send_message.call_args.kwargs["text"]

    async def test_sub_guest_in_child_chat_promotes_waiting_person(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',2,?)""",
            (json.dumps([{"chat_id": "-200", "chat_name": None, "username": "dave", "user_id": "7", "timestamp": "t"}]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','5','erin','going',1)")
        conn.commit()

        _, ctx = await self._click("sub", "-200", 5, "erin")

        dave_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND user_id='7'"
        ).fetchone()
        assert dave_row == ("going",)
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(wl_row[0]) == []
        assert "moved from the Waitlist to Going" in ctx.bot.send_message.call_args.kwargs["text"]

    async def test_sub_guest_with_empty_waitlist_is_a_no_op_promotion(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]',?,'[]')""",
            (json.dumps(["alice (1)"]), json.dumps({"alice": 2})),
        )
        conn.commit()

        _, ctx = await self._click("sub", "-100", 1, "alice")

        assert ctx.bot.send_message.call_args is None
        row = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        assert row == (1,)

class TestWaitlistCommandCleansUpStaleDuplicates:
    """/waitlist applies defensive dedup and persists the cleanup to the
    DB, so pre-existing stale duplicate person-entries (e.g. accumulated
    before click-time dedup existed) don't keep resurfacing."""

    async def test_stale_duplicates_shown_deduped_and_persisted(self, db_path):
        conn = sqlite3.connect(db_path)
        entries = [
            {"chat_id": "-100", "chat_name": None, "username": "Andr", "user_id": "1", "timestamp": f"2026-01-01 00:00:0{i}"}
            for i in range(6)
        ]
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps(entries),),
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert text.count("Andr") == 1

        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        cleaned = json.loads(row[0])
        assert len(cleaned) == 1

    async def test_guest_slots_not_deduped_by_waitlist_command(self, db_path):
        conn = sqlite3.connect(db_path)
        entries = [
            {"chat_id": "-100", "chat_name": None, "username": "andr", "user_id": "1", "timestamp": "t1", "is_guest": True},
            {"chat_id": "-100", "chat_name": None, "username": "andr", "user_id": "1", "timestamp": "t2", "is_guest": True},
        ]
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps(entries),),
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "\\(2\\)" in text
        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert len(json.loads(row[0])) == 2

class TestWaitlistGuestRenderingMatchesGoing:
    """Real bug found via user report: guest-slot entries in the Waitlist
    were rendered identically to person entries (Standby icon + mention),
    misleadingly showing the OWNER as if THEY were personally waiting.
    Guest entries now render exactly like the going-list's own guest
    lines (ICON_GUEST, 'N, from: <owner>'), grouped by owner - multiple
    queued slots collapse into one line with a count."""

    async def test_waitlist_command_groups_guest_slots_like_going(self, db_path):
        conn = sqlite3.connect(db_path)
        entries = [
            {"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t1"},
            {"chat_id": "-100", "chat_name": None, "username": "alice", "user_id": "1", "timestamp": "t2", "is_guest": True},
            {"chat_id": "-100", "chat_name": None, "username": "alice", "user_id": "1", "timestamp": "t3", "is_guest": True},
        ]
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps(entries),),
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "carol" in text
        assert "⊕ 2, from:" in text
        # The guest line must NOT use the Standby icon (that would be the
        # old, wrong "person waiting" rendering)
        guest_line = [l for l in text.split("\n") if "alice" in l][0]
        assert "💤" not in guest_line

    async def test_waitlist_command_child_chat_also_groups_guests(self, db_path):
        conn = sqlite3.connect(db_path)
        entries = [
            {"chat_id": "-200", "chat_name": None, "username": "dave", "user_id": "7", "timestamp": "t1", "is_guest": True},
            {"chat_id": "-200", "chat_name": None, "username": "dave", "user_id": "7", "timestamp": "t2", "is_guest": True},
            {"chat_id": "-200", "chat_name": None, "username": "dave", "user_id": "7", "timestamp": "t3", "is_guest": True},
        ]
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (json.dumps(entries),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-200, chat_type="supergroup")
        user = make_user(user_id=7)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.waitlist_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "⊕ 3, from:" in text

    async def test_post_render_also_groups_guest_slots(self, db_path):
        """The actual post's own Waitlist section (not just /waitlist)
        must use the same corrected format - both consume the same
        underlying _render_waitlist_local/_render_waitlist_all."""
        waitlist = [
            {"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t1"},
            {"chat_id": "-100", "chat_name": None, "username": "alice", "user_id": "1", "timestamp": "t2", "is_guest": True},
            {"chat_id": "-100", "chat_name": None, "username": "alice", "user_id": "1", "timestamp": "t3", "is_guest": True},
        ]
        count, text = event_engine._render_waitlist_local(waitlist, "-100")
        assert count == 3
        assert "carol" in text
        assert "⊕ 2, from:" in text

class TestMasterPostWaitlistBelowGoingFromSections:
    """Real ordering bug found and fixed: the main hub's own post
    previously showed Waitlist BEFORE the 'Going from <child chat>'
    sections, contradicting the intended reading order (Going, Not Going,
    Going from every child, THEN Waitlist at the bottom). The child
    chat's own post was already correctly ordered."""

    async def test_waitlist_appears_after_going_from_child_sections(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data, waitlist_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',5,?,'visible')""",
            (
                json.dumps(["alice (1)"]),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t1"}]),
            ),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','5','erin','going',0)")
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        main_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        text = main_call.kwargs["text"]

        going_from_idx = text.index("Going from Child Group")
        waitlist_idx = text.index("*Waitlist*")
        assert going_from_idx < waitlist_idx

class TestWaitlistMechanicsUnaffectedByVisibility:
    """Verified: adding/promoting from the Waitlist is entirely independent
    of waitlist_visibility - visibility only controls RENDERING, never the
    underlying mechanics. Going/NotGoing/Add/Remove Guest all correctly
    queue/promote people even when the Waitlist is hidden from view."""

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
        return query, ctx

    async def test_going_at_capacity_queues_correctly_when_hidden(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,'hidden')""",
            (json.dumps(["alice (1)", "bob (2)"]),),
        )
        conn.commit()

        query, _ = await self._click("going", "-100", 3, "carol")

        assert "Waitlist" in query.answer.call_args.kwargs.get("text", "")
        row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        wl = json.loads(row[0])
        assert len(wl) == 1 and wl[0]["username"] == "carol"

    async def test_promotion_and_announcement_still_fire_when_hidden(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data, waitlist_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,?,'hidden')""",
            (
                json.dumps(["alice (1)", "bob (2)"]),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t1"}]),
            ),
        )
        conn.commit()

        _, ctx = await self._click("notgoing", "-100", 2, "bob")

        carol_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='carol'"
        ).fetchone()
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert carol_row == ("going",)
        assert json.loads(wl_row[0]) == []
        assert ctx.bot.send_message.call_args is not None  # announcement fires despite hidden display

class TestCrossChatWaitlistDuplicateBlocked:
    """Real bug found while investigating a user report: cross-chat
    protection only checked event_users status='going', never the
    Waitlist - meaning someone already queued in chat A's waitlist could
    click Going in chat B (also full) and end up double-queued in BOTH,
    silently getting the same generic "added to Waitlist" alert both
    times with no indication anything was wrong. Now blocked with the
    same "already added elsewhere" warning a confirmed going registration
    gets."""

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

    async def test_already_waitlisted_in_chat_a_blocked_from_queuing_in_chat_b(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',1)""",
            (json.dumps(["someoneelse (999)"]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','childA')")
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-300','-100','childB')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-300','3','-visible','group')")
        conn.commit()

        await self._click("going", "-200", 7, "frank")  # queued in chat A's waitlist
        query2 = await self._click("going", "-300", 7, "frank")  # should be BLOCKED, not double-queued

        assert query2.answer.call_args.kwargs.get("show_alert") is True
        assert "already added to this event" in query2.answer.call_args.kwargs.get("text", "")

        wl = json.loads(conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()[0])
        frank_entries = [e for e in wl if e["username"] == "frank"]
        assert len(frank_entries) == 1

    async def test_add_guest_not_blocked_by_unrelated_waitlist_entry_elsewhere(self, db_path):
        """The new check only applies to 'going' - Add Guest for someone
        already confirmed going in THIS chat shouldn't be blocked just
        because they have an unrelated stale waitlist entry in another
        chat."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',10,?)""",
            (json.dumps([{"chat_id": "-200", "chat_name": None, "username": "frank", "user_id": "7", "timestamp": "t"}]),),
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-300','-100','childB')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-300','3','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-300','7','frank','going',0)")
        conn.commit()

        query = await self._click("add", "-300", 7, "frank")

        await asyncio.sleep(0)       # the plain answer is sent in the background
        assert query.answer.call_args.kwargs.get("show_alert") is not True
        row = conn.execute("SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-300' AND user_id='7'").fetchone()
        assert row == (1,)

class TestDropallGuests:
    """Items 7+8: 'Remove' button renamed to 'Drop', with a new 'ALL'
    button next to it that drops ALL of the clicking user's own guests
    at once (callback_data 'dropall_'), rather than one at a time via
    'sub'. Since this can free MULTIPLE capacity slots simultaneously
    (not just one), it must promote once per freed slot and send an
    announcement for EACH promoted person, not just the first."""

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
        return query, ctx

    async def test_dropall_master_zeros_guests_and_promotes_all_waiting(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]',?,'[]',4,?)""",
            (
                json.dumps(["alice (1)"]),
                json.dumps({"alice": 3}),
                json.dumps([
                    {"chat_id": "-100", "chat_name": None, "username": "bob", "user_id": "2", "timestamp": "t1"},
                    {"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t2"},
                ]),
            ),
        )
        conn.commit()

        _, ctx = await self._click("dropall", "-100", 1, "alice")

        alice_row = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()
        bob_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='bob'"
        ).fetchone()
        carol_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='carol'"
        ).fetchone()
        wl_row = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()
        assert alice_row == (0,)
        assert bob_row == ("going",)
        assert carol_row == ("going",)
        assert json.loads(wl_row[0]) == []
        assert ctx.bot.send_message.call_count == 2  # both bob and carol get announced

    async def test_dropall_child_zeros_guests_and_promotes_all_waiting(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',3,?)""",
            (
                json.dumps([
                    {"chat_id": "-200", "chat_name": None, "username": "dave", "user_id": "20", "timestamp": "t1"},
                ]),
            ),
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','10','erin','going',2)"
        )
        conn.commit()

        _, ctx = await self._click("dropall", "-200", 10, "erin")

        row = conn.execute("SELECT guests FROM event_users WHERE event_id='ev1' AND user_id='10'").fetchone()
        assert row == (0,)
        assert conn.execute("SELECT event_id FROM events WHERE event_id='ev1'").fetchone() is not None, "the event itself is untouched"
        wl_data = conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()[0]
        assert json.loads(wl_data) == []
        assert ctx.bot.send_message.call_count >= 1  # dave gets promoted and announced

    async def test_dropall_no_guests_is_a_noop(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]')""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()

        _, ctx = await self._click("dropall", "-100", 1, "alice")

        row = conn.execute("SELECT counters_data FROM events WHERE event_id='ev1'").fetchone()
        assert json.loads(row[0]) == {}
        ctx.bot.send_message.assert_not_called()
