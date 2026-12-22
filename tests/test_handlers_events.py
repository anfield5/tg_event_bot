"""
Handler tests: /newevent, /editevent, /notify, /shareevent and the per-event flags.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── /newevent ─────────────────────────────────────────────────────────────────

class TestNewevent:
    """Tests for the /newevent command handler."""

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        """Suppress all Google Sheets calls globally for this class."""
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet",   new_callable=AsyncMock) as os_:
            ws = AsyncMock()
            ws.append_row = AsyncMock()
            os_.return_value = AsyncMock(worksheet=AsyncMock(return_value=ws))
            yield

    async def test_creates_event_in_db(self, db_path):
        # Running /newevent "Party Night" should insert a row into events
        chat    = make_chat(chat_id=-100123)
        ctx     = make_context(args=["Party", "Night"])
        upd     = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM events WHERE chat_id = '-100123'")
        rows = cursor.fetchall()
        conn.close()
        assert len(rows) == 1
        assert rows[0][0] == "Party Night"

    async def test_events_sheet_created_by_column_is_numeric_user_id(self, db_path):
        """Real bug fixed (item 1): the Events sheet's 4th column
        (Created By) wrote the creator's username, not their numeric
        user_id as requested. Overrides this class's autouse Sheets
        patch locally to inspect exactly what got appended."""
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=777, username="thecreator")
        ctx  = make_context(args=["Party", "Night"])
        upd  = make_update(chat=chat, user=user)
        insert_premium(db_path, chat_id="-100123")

        ws = AsyncMock()
        fake_ss = AsyncMock(worksheet=AsyncMock(return_value=ws))
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet123"), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await handlers.newevent(upd, ctx)

        appended_row = ws.append_row.call_args.args[0]
        created_by_value = appended_row[3]  # 4th column (0-indexed position 3)
        assert created_by_value == "777", f"expected the numeric user_id, got {created_by_value!r}"

    async def test_created_date_written_to_db_first_then_reused_for_sheets(self, db_path):
        """Item 2: created_date is written to the events table itself
        (not just the Google Sheet), and the Sheets export uses that
        SAME value rather than computing a fresh, possibly-drifted
        timestamp at write time."""
        chat = make_chat(chat_id=-100123)
        user = make_user(user_id=777, username="thecreator")
        ctx  = make_context(args=["Party", "Night"])
        upd  = make_update(chat=chat, user=user)
        insert_premium(db_path, chat_id="-100123")

        ws = AsyncMock()
        fake_ss = AsyncMock(worksheet=AsyncMock(return_value=ws))
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet123"), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        db_created_date = conn.execute("SELECT created_date FROM events WHERE chat_id='-100123'").fetchone()[0]
        assert db_created_date is not None, "created_date must be persisted in the DB, not just the Sheet"

        appended_row = ws.append_row.call_args.args[0]
        sheet_created_date = appended_row[2]  # 3rd column (CREATED_AT)
        assert sheet_created_date == db_created_date, "the Sheet must reuse the exact value written to the DB"

    async def test_sends_message_to_chat(self, db_path):
        chat = make_chat(chat_id=-100123)
        bot  = make_bot()
        ctx  = make_context(bot=bot, args=["My Event"])
        upd  = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        bot.send_message.assert_awaited_once()
        call_kwargs = bot.send_message.call_args
        # chat_id is passed as string by the handler (str(update.effective_chat.id))
        sent_to = call_kwargs.kwargs.get("chat_id") or (call_kwargs.args[0] if call_kwargs.args else None)
        assert str(sent_to) == "-100123"

    async def test_sends_open_state_keyboard_not_verification(self, db_path):
        """
        Regression test: the keyboard sent alongside a freshly created event
        must be the OPEN state (Going/Not Going/ADD/Drop/ALL/Verify/
        Cancel) - NOT the verification-mode-only keyboard (Add Extra
        Player/Save & Close Event). A stale hardcoded event_status value at
        the call site once caused every new event to display with the wrong
        (verification-only) buttons despite event_status=0 being stored
        correctly in the DB.
        """
        chat = make_chat(chat_id=-100123)
        bot  = make_bot()
        ctx  = make_context(bot=bot, args=["My Event"])
        upd  = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        bot.send_message.assert_awaited_once()
        keyboard = bot.send_message.call_args.kwargs.get("reply_markup")
        assert keyboard is not None, "newevent must send a keyboard"
        flat = [btn for row in keyboard.inline_keyboard for btn in row]
        texts = [b.text for b in flat]

        assert any("Going" in t for t in texts), "open-state Going button missing"
        assert any("Not Going" in t for t in texts), "open-state Not Going button missing"
        assert any("ADD" in t for t in texts), "open-state ADD button missing"
        assert any("DROP" in t for t in texts), "open-state Drop button missing"
        assert any("ALL" in t for t in texts), "open-state ALL button missing"
        assert any("Verify" in t for t in texts), "Verify button missing"
        assert any("Cancel" in t for t in texts), "Cancel button missing"

        # And NOT the verification-only keyboard
        assert not any("Save & Close Event" in t for t in texts), \
            "must not show the verification-mode keyboard on a freshly opened event"

    async def test_missing_name_replies_error(self, db_path):
        # No args → must send an error, NOT insert a row
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=[])

        await handlers.newevent(upd, ctx)

        msg.reply_text.assert_awaited_once()
        reply_text = msg.reply_text.call_args.args[0]
        assert "error" in reply_text.lower() or "❌" in reply_text

    async def test_invalid_date_replies_error(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["Party", "-date", "bad_date"])

        await handlers.newevent(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "❌" in msg.reply_text.call_args.args[0]

    async def test_date_stored_in_db(self, db_path):
        chat = make_chat(chat_id=-100123)
        bot  = make_bot()
        ctx  = make_context(bot=bot, args=["Party", "-date", "14.07.2026"])
        upd  = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT event_date FROM events WHERE chat_id = '-100123'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] == "14.07.2026"

    async def test_date_with_time_stored_in_db(self, db_path):
        chat = make_chat(chat_id=-100123)
        bot  = make_bot()
        ctx  = make_context(bot=bot, args=["Party", "-date", "14.07.2026", "19:00"])
        upd  = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT event_date FROM events WHERE chat_id = '-100123'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] == "14.07.2026 19:00"

    async def test_no_date_stored_as_null(self, db_path):
        chat = make_chat(chat_id=-100123)
        bot  = make_bot()
        ctx  = make_context(bot=bot, args=["Party"])
        upd  = make_update(chat=chat)

        await handlers.newevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT event_date FROM events WHERE chat_id = '-100123'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] is None

# ── /editevent ────────────────────────────────────────────────────────────────

class TestEditevent:

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet",   new_callable=AsyncMock), \
             patch("handlers.update_all_shared_views", new_callable=AsyncMock):
            yield

    async def test_updates_event_name(self, db_path):
        insert_event(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["New", "Name"])

        await handlers.editevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM events WHERE event_id = 'ev1'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] == "New Name"

    async def test_updates_date_when_flag_provided(self, db_path):
        insert_event(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        upd  = make_update(chat=chat)
        ctx  = make_context(args=["Party", "-date", "01.01.2027"])

        await handlers.editevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT event_date FROM events WHERE event_id = 'ev1'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] == "01.01.2027"

    async def test_does_not_change_date_if_flag_absent(self, db_path):
        # Insert an event that already has a date
        insert_event(db_path, chat_id="-100123", event_date="25.12.2026")
        chat = make_chat(chat_id=-100123)
        upd  = make_update(chat=chat)
        ctx  = make_context(args=["New Name"])  # no -date flag

        await handlers.editevent(upd, ctx)

        conn   = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT event_date FROM events WHERE event_id = 'ev1'")
        row = cursor.fetchone()
        conn.close()
        assert row[0] == "25.12.2026", "Existing date must be preserved when -date is not supplied"

    async def test_no_active_event_replies_error(self, db_path):
        # DB is empty — no event to edit
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["New Name"])

        await handlers.editevent(upd, ctx)

        msg.reply_text.assert_awaited_once()

    async def test_invalid_date_replies_error(self, db_path):
        insert_event(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["Party", "-date", "bad"])

        await handlers.editevent(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "❌" in msg.reply_text.call_args.args[0]

# ── /notify ───────────────────────────────────────────────────────────────────

class TestNotify:

    async def test_pings_users_who_have_not_responded(self, db_path):
        # Insert an event + two users; neither has responded
        insert_event(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob',  '2','active')")
        conn.commit()
        conn.close()

        bot  = make_bot()
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await handlers.notify(upd, ctx)

        # The actual ping now goes to the resolved chat_id via send_message,
        # not reply_text - identical destination here since the command was
        # called directly in the group.
        assert bot.send_message.await_count >= 1
        assert bot.send_message.call_args.kwargs["chat_id"] == "-100123"

    async def test_skips_users_who_already_responded(self, db_path):
        # alice is going → must NOT be pinged
        insert_event(
            db_path, chat_id="-100123",
            going=json.dumps(["alice (111)"]),
        )
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','111','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.notify(upd, ctx)

        # Should reply with "all responded" message, not a mention
        replies = [call.args[0] for call in msg.reply_text.call_args_list]
        assert any("responded" in r.lower() or "✅" in r for r in replies)

    async def test_no_active_event_replies_error(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await handlers.notify(upd, ctx)

        msg.reply_text.assert_awaited_once()

class TestShareevent:
    """Covers bug #6: /shareevent must default to -onlycount when no mode prefix is given."""

    def _admin_context(self):
        bot = make_bot()  # get_chat_member defaults to "administrator"
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=42))
        return make_context(bot=bot)

    async def test_defaults_to_onlycount_when_no_mode_given(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-200"]  # target only, no mode flag

        await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT share_mode FROM event_shares WHERE event_id='ev1' AND chat_id='-200'")
        row = cursor.fetchone()
        conn.close()
        assert row == ("-onlycount",)

    async def test_explicit_visible_flag_still_overrides_default(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-200", "-mgl", "visible"]

        await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT share_mode FROM event_shares WHERE event_id='ev1' AND chat_id='-200'")
        row = cursor.fetchone()
        conn.close()
        assert row == ("-visible",)

    async def test_blocks_after_reaching_the_default_limit_of_3(self, db_path):
        """
        /shareevent's FREE-tier limit (all_features.shareevent.limit_count,
        default 3, since shareevent's min_tier is FREE) - the 4th DISTINCT
        event shared to the same target chat from a FREE hub must be
        rejected with the exact requested message.
        """
        for i in range(3):
            insert_event(db_path, event_id=f"ev{i}", chat_id=MAIN_CHAT)
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                "VALUES (?, '-200', ?, '-oc', 'group')",
                (f"ev{i}", str(i)),
            )
            conn.commit()
            conn.close()

        # A 4th, brand new event from the same hub, targeting the same chat
        insert_event(db_path, event_id="ev_new", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-200"]

        await handlers.shareevent(upd, ctx)

        # Must NOT have created a 4th share row
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM event_shares WHERE chat_id='-200'")
        count = cursor.fetchone()[0]
        conn.close()
        assert count == 3, "the 4th share must have been rejected"

        sent_text = ctx.bot.send_message.call_args.kwargs.get("text", "")
        assert sent_text == (
            "You've reached the /shareevent limit for this target (3). "
            "Contact the bot owner to raise or remove it."
        )

    async def test_pro_hub_is_not_limited_by_default(self, db_path):
        """A PRO hub is ABOVE shareevent's min_tier (FREE), so it's
        unlimited by construction - must NOT hit the FREE-tier cap."""
        insert_premium(db_path, chat_id=MAIN_CHAT)
        for i in range(3):
            insert_event(db_path, event_id=f"ev{i}", chat_id=MAIN_CHAT)
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                "VALUES (?, '-200', ?, '-oc', 'group')",
                (f"ev{i}", str(i)),
            )
            conn.commit()
            conn.close()

        insert_event(db_path, event_id="ev_new", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-200"]

        await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM event_shares WHERE chat_id='-200'")
        count = cursor.fetchone()[0]
        conn.close()
        assert count == 4, "PRO hubs must not be limited by the FREE-tier default"

    async def test_clearing_the_limit_via_updatefeature_removes_it(self, db_path):
        """limit_count only applies while set - clearing it (via
        /updatefeature ... -limit 0) lifts the cap for FREE hubs too."""
        owner.update_feature_flag("shareevent", "FREE", limit_count=None, db_path=db_path)
        for i in range(3):
            insert_event(db_path, event_id=f"ev{i}", chat_id=MAIN_CHAT)
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                "VALUES (?, '-200', ?, '-oc', 'group')",
                (f"ev{i}", str(i)),
            )
            conn.commit()
            conn.close()

        insert_event(db_path, event_id="ev_new", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-200"]

        await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM event_shares WHERE chat_id='-200'")
        count = cursor.fetchone()[0]
        conn.close()
        assert count == 4, "limit was explicitly cleared, must not be enforced"

    async def test_free_tier_limit_is_per_target_not_global(self, db_path):
        """3 shares to target A must not block sharing to a DIFFERENT target B."""
        for i in range(3):
            insert_event(db_path, event_id=f"ev{i}", chat_id=MAIN_CHAT)
            conn = sqlite3.connect(db_path)
            conn.execute(
                "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                "VALUES (?, '-200', ?, '-oc', 'group')",
                (f"ev{i}", str(i)),
            )
            conn.commit()
            conn.close()

        insert_event(db_path, event_id="ev_new", chat_id=MAIN_CHAT)
        chat = make_chat(chat_id=int(MAIN_CHAT), chat_type="supergroup")
        user = make_user(user_id=1, username="admin")
        upd  = make_update(chat=chat, user=user)
        ctx  = self._admin_context()
        ctx.args = ["-300"]  # a different target

        await handlers.shareevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM event_shares WHERE chat_id='-300'")
        count = cursor.fetchone()[0]
        conn.close()
        assert count == 1, "a different target must have its own separate limit"

class TestNeweventSelfHealsOrphanedEvent:
    """Architecture decision: instead of a manual /cancelevent command,
    /newevent itself lazily verifies the old active event's message is
    still alive (via a non-destructive copy+delete ping) before
    warning about it. If the message is genuinely gone (deleted by an
    admin, bot lost access, etc.), the orphan is silently auto-closed
    in DB+Sheets and NO warning is shown at all - zero admin action
    needed, unlike the removed /cancelevent escape hatch."""

    async def _insert_orphan(self, db_path, event_id="ev_orphan", chat_id="-1",
                              message_id="999", created_by="1"):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data, created_by_user_id) "
            "VALUES (?, ?, ?, 'OldDeletedEvent', '👍', '❌', 0, '[]', '[]', '{}', '[]', ?)",
            (event_id, chat_id, message_id, created_by),
        )
        conn.commit()
        conn.close()

    async def test_deleted_message_is_silently_healed_no_warning(self, db_path):
        await self._insert_orphan(db_path)
        bot = make_bot()
        bot.copy_message = AsyncMock(side_effect=Exception("message to copy not found"))
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["BrandNewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        all_replies = [c.args[0] for c in msg.reply_text.call_args_list if c.args]
        assert not any("already an active event" in r for r in all_replies)

    async def test_deleted_message_orphan_gets_cancelled_in_db(self, db_path):
        await self._insert_orphan(db_path)
        bot = make_bot()
        bot.copy_message = AsyncMock(side_effect=Exception("message to copy not found"))
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["BrandNewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev_orphan'").fetchone()[0]
        assert status == -1

    async def test_copy_succeeds_delete_cleans_up_the_probe(self, db_path):
        """The verification copy must be cleaned up afterward (not left
        behind as a visible duplicate message in the chat)."""
        await self._insert_orphan(db_path)
        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["BrandNewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        bot.copy_message.assert_awaited_once()
        bot.delete_message.assert_awaited_once_with(chat_id=-1, message_id=12345)

    async def test_live_message_still_warns_normally(self, db_path):
        """Confirm the fix doesn't over-correct - a genuinely live old
        event must still produce the warning, unchanged."""
        await self._insert_orphan(db_path)
        bot = make_bot()  # default copy_message succeeds - message is "alive"
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["BrandNewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        all_replies = [c.args[0] for c in msg.reply_text.call_args_list if c.args]
        assert any("already an active event" in r for r in all_replies)

        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev_orphan'").fetchone()[0]
        assert status == 0, "a genuinely live event must NOT be auto-cancelled"

    async def test_no_message_id_is_treated_as_orphaned(self, db_path):
        """An event with no message_id at all (shouldn't normally
        happen, but defensively) must be treated as unreachable rather
        than crashing on int(None)."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev_nomsg','-1',NULL,'NoMessage','👍','❌',0,'[]','[]','{}','[]')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["BrandNewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)  # must not raise

        all_replies = [c.args[0] for c in msg.reply_text.call_args_list if c.args]
        assert not any("already an active event" in r for r in all_replies)

class TestNeweventWarnsOnExistingActiveEvent:
    """Missing warning found and fixed: /newevent previously created a new
    event with zero acknowledgment that an older active event already
    existed, leaving it orphaned (still clickable for participants, but no
    longer reachable via /waitlist, /editevent etc which target the
    latest event)."""

    async def test_no_warning_when_no_existing_event(self, db_path):
        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["FirstParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        assert not any(
            "already an active event" in c.args[0] for c in msg.reply_text.call_args_list
        )

    async def test_warns_when_creating_second_event_while_first_still_active(self, db_path):
        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)

        msg1 = make_message(chat=chat)
        upd1 = make_update(chat=chat, user=user, message=msg1)
        ctx1 = make_context(bot=bot, args=["FirstParty"])
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd1, ctx1)

        msg2 = make_message(chat=chat)
        upd2 = make_update(chat=chat, user=user, message=msg2)
        ctx2 = make_context(bot=bot, args=["SecondParty"])
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd2, ctx2)

        warning_calls = [c.args[0] for c in msg2.reply_text.call_args_list if "already an active event" in c.args[0]]
        assert len(warning_calls) == 1
        assert "FirstParty" in warning_calls[0]

    async def test_no_warning_when_previous_event_is_closed(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','OldParty','👍','❌',2,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["NewParty"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        assert not any(
            "already an active event" in c.args[0] for c in msg.reply_text.call_args_list
        )

class TestEditeventVisibilityAndLimitChanges:
    """Verified: /editevent correctly handles limit and visibility changes
    both together and independently, with people already in the Waitlist."""

    async def test_raising_limit_and_visibility_together_promotes_correctly(self, db_path):
        conn = sqlite3.connect(db_path)
        insert_premium(db_path, chat_id="-100")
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

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=admin_user, message=msg)
        ctx = make_context(bot=bot, args=["-limit", "3", "-wl", "visible"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT waitlist_data, waitlist_visibility, total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row[1] == "visible"
        assert row[2] == 3
        carol_row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='carol'"
        ).fetchone()
        assert carol_row == ("going",)
        assert json.loads(row[0]) == []
        assert bot.send_message.call_count == 1

    async def test_visibility_only_change_does_not_falsely_promote(self, db_path):
        conn = sqlite3.connect(db_path)
        insert_premium(db_path, chat_id="-100")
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

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=admin_user, message=msg)
        ctx = make_context(bot=bot, args=["-limit", "2", "-wl", "onlycount"])  # same limit, viz change only

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT going_data, waitlist_data, waitlist_visibility FROM events WHERE event_id='ev1'").fetchone()
        assert row[2] == "onlycount"
        assert "carol" not in row[0]
        assert len(json.loads(row[1])) == 1
        assert bot.send_message.call_count == 0

    async def test_onlycount_rendering_shows_count_not_names_after_switch(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data, waitlist_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]',2,?,'onlycount')""",
            (
                json.dumps(["alice (1)", "bob (2)"]),
                json.dumps([{"chat_id": "-100", "chat_name": None, "username": "carol", "user_id": "3", "timestamp": "t1"}]),
            ),
        )
        conn.commit()

        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.edit_message_text = AsyncMock()
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        text = ctx.bot.edit_message_text.call_args_list[0].kwargs["text"]
        assert "carol" not in text
        assert "Waitlist:* 1" in text

class TestNotgoingVisibilityFlags:
    """New -ngl/-notgoinglist flag (visible/hidden/onlycount) for
    /newevent and /editevent, decoupled from -limit's own -w/-waitlist
    flag. Ungated - available at every tier, matching Not Going's
    always-been-visible-to-everyone prior behavior."""

    async def test_newevent_ngl_hidden(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-ngl", "hidden"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT notgoing_visibility FROM events WHERE name='Party'").fetchone()
        assert row == ("hidden",)

    async def test_newevent_without_ngl_defaults_visible(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT notgoing_visibility FROM events WHERE name='Party'").fetchone()
        assert row == ("visible",)

    async def test_editevent_ngl_independent_of_limit(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, notgoing_visibility)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]','visible')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-ngl", "onlycount"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT notgoing_visibility, total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row == ("onlycount", None)

    async def test_post_render_respects_ngl_hidden_no_extra_blank_lines(self, db_path):
        """Real bug found and fixed: when both notgoing AND waitlist are
        hidden, the section separator produced doubled blank lines
        (4 newlines instead of 2) before the TOTAL line."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, notgoing_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,?,'{}','[]','hidden')""",
            (json.dumps(["alice (1)"]), json.dumps(["bob"])),
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        text = bot.edit_message_text.call_args_list[0].kwargs["text"]
        assert "Not Going" not in text
        assert "\n\n\n" not in text  # no doubled blank line

    async def test_post_render_ngl_onlycount_shows_count_not_names(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, notgoing_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]',?,'{}','[]','onlycount')""",
            (json.dumps(["bob (1)", "carol (2)"]),),
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        text = bot.edit_message_text.call_args_list[0].kwargs["text"]
        assert "Not Going:* 2" in text
        assert "bob" not in text
        assert "carol" not in text

class TestChildChatNotgoingDisplay:
    """Item 3+6: Not Going list now displays in shareevent'd (child)
    posts too, with per-share override support (share_notgoing_visibility
    in event_shares) - if not overridden, inherits the event's own
    notgoing_visibility default."""

    async def test_share_override_visible_despite_event_default_hidden(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, notgoing_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','hidden')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type, share_notgoing_visibility) "
            "VALUES ('ev1','-200','2','-visible','group','visible')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','5','dave','notgoing',0)"
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200)
        text = child_call.kwargs["text"]
        assert "Not Going" in text
        assert "dave" in text

    async def test_no_override_inherits_event_default(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, notgoing_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','hidden')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-300','3','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-300','6','erin','notgoing',0)"
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -300)
        text = child_call.kwargs["text"]
        assert "Not Going" not in text

    async def test_share_waitlist_override_also_works(self, db_path):
        """share_waitlist_visibility override behaves the same way -
        previously the child ALWAYS used the event's own waitlist
        setting unconditionally, ignoring any per-share override."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, total_limit, waitlist_data, waitlist_visibility)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',5,?,'hidden')""",
            (json.dumps([{"chat_id": "-200", "chat_name": None, "username": "frank", "user_id": "7", "timestamp": "t1"}]),),
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type, share_waitlist_visibility) "
            "VALUES ('ev1','-200','2','-visible','group','visible')"
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200)
        text = child_call.kwargs["text"]
        assert "Waitlist" in text
        assert "frank" in text

class TestShareeventNewFlagSyntax:
    """Item 6: /shareevent's old positional -visible/-hidden/-onlycount
    mode moved behind an explicit -mgl/-maingoinglist flag, plus two new
    flags -sngl/-sharenotgoing and -swl/-sharewaitlist (same visibility
    vocabulary), storing per-share overrides in event_shares."""

    async def test_all_three_flags_together(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200", "-mgl", "visible", "-sngl", "onlycount", "-swl", "hidden"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute(
            "SELECT share_mode, share_notgoing_visibility, share_waitlist_visibility FROM event_shares WHERE chat_id='-200'"
        ).fetchone()
        assert row == ("-visible", "onlycount", "hidden")

    async def test_long_form_flag_names_also_work(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[
            "-200", "-maingoinglist", "hidden", "-sharenotgoinglist", "visible", "-sharewaitlist", "onlycount",
        ])

        await handlers.shareevent(upd, ctx)

        row = conn.execute(
            "SELECT share_mode, share_notgoing_visibility, share_waitlist_visibility FROM event_shares WHERE chat_id='-200'"
        ).fetchone()
        assert row == ("-hidden", "visible", "onlycount")

    async def test_no_flags_defaults_preserved(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-300"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute(
            "SELECT share_mode, share_notgoing_visibility, share_waitlist_visibility FROM event_shares WHERE chat_id='-300'"
        ).fetchone()
        assert row == ("-onlycount", None, None)

    async def test_target_can_appear_after_flags(self, db_path):
        """Target extraction is order-independent - the first non-flag
        token is treated as the target, regardless of position."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-mgl", "visible", "-400"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute(
            "SELECT share_mode FROM event_shares WHERE chat_id='-400'"
        ).fetchone()
        assert row == ("-visible",)

class TestClickabilityFlag:
    """Item 3: new -clc/-clickability flag (on/off) for /newevent,
    /editevent, /shareevent - controls whether names in the event post
    are clickable mentions or plain text. Default 'on' (matching every
    event's behavior prior to this flag existing). event_shares'
    share_clickability provides a per-share override, same pattern as
    -sngl/-swl."""

    async def test_newevent_clc_off(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-clc", "off"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT clickability FROM events WHERE name='Party'").fetchone()
        assert row == ("off",)

    async def test_newevent_clc_rejected_on_free_hub(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party", "-clc", "off"])

        await handlers.newevent(upd, ctx)

        assert "requires a higher tier" in msg.reply_text.call_args.args[0]
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT * FROM events WHERE name='Party'").fetchone()
        assert row is None

    async def test_newevent_without_clc_defaults_on(self, db_path):
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["Party"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock):
            await handlers.newevent(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT clickability FROM events WHERE name='Party'").fetchone()
        assert row == ("on",)

    async def test_editevent_clickability_independent_of_other_flags(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]','on')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-clickability", "off"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.editevent(upd, ctx)

        row = conn.execute("SELECT clickability, total_limit FROM events WHERE event_id='ev1'").fetchone()
        assert row == ("off", None)

    async def test_shareevent_clc_stored_per_share(self, db_path):
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200", "-clc", "off"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute("SELECT share_clickability FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row == ("off",)

    async def test_post_renders_plain_text_when_clickability_off(self, db_path):
        db.track_user("-100", "alice", "active", user_id="1", first_name="Alice", last_name="A")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]','off')""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        text = bot.edit_message_text.call_args_list[0].kwargs["text"]
        assert "Alice A" in text
        assert "tg://user" not in text

    async def test_editevent_clc_rejected_on_free_hub(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100123','1','Party','👍','❌',0,'[]','[]','{}','[]','on')"""
        )
        conn.commit()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-clc", "off"])

        await handlers.editevent(upd, ctx)

        assert "requires a higher tier" in msg.reply_text.call_args.args[0]
        row = conn.execute("SELECT clickability FROM events WHERE event_id='ev1'").fetchone()
        assert row == ("on",)  # unchanged

    async def test_shareevent_clc_rejected_on_free_hub(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200", "-clc", "off"])

        await handlers.shareevent(upd, ctx)

        sent = bot.send_message.call_args
        assert "requires a higher tier" in sent.kwargs.get("text", "")
        row = conn.execute("SELECT * FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row is None  # share was never created

    async def test_shareevent_without_clc_still_works_on_free_hub(self, db_path):
        """Not passing -clc at all must not be gated - only USING the
        flag requires the tier."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute("SELECT share_clickability FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row == (None,)

    async def test_per_share_override_beats_event_default(self, db_path):
        """A share with its OWN clickability override must use that
        override, not the event's own setting - even in the opposite
        direction (event off, share on)."""
        db.track_user("-200", "bob", "active", user_id="2", first_name="Bob", last_name="B")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','off')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type, share_clickability) "
            "VALUES ('ev1','-200','2','-visible','group','on')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','2','bob','going',0)"
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200)
        text = child_call.kwargs["text"]
        assert "[Bob B](tg://user?id=2)" in text

class TestClickabilityOnMakesEverySectionClickable:
    """Item 2/3: with clickability=on, EVERY section of a rendered post
    must produce genuine [Name](tg://user?id=...) mentions, not just
    have the DB flag set correctly - covering the master hub's own
    going/not going/guests/waitlist AND its cross-reference to a child
    chat's participants, plus a child's own separate post."""

    async def test_master_post_every_section_is_clickable(self, db_path):
        # Real people on file for every section: hub-going, hub-notgoing,
        # hub-guest-contributor, hub-waitlist, and a CHILD chat's going
        # participant shown via the master's own cross-reference section.
        db.track_user("-100", "alice",   "active", user_id="1", first_name="Alice",   last_name="A")
        db.track_user("-100", "bob",     "active", user_id="2", first_name="Bob",     last_name="B")
        db.track_user("-100", "carol",   "active", user_id="3", first_name="Carol",   last_name="C")
        db.track_user("-200", "dave",    "active", user_id="4", first_name="Dave",    last_name="D")

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data,
               waitlist_data, waitlist_visibility, clickability)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'["alice (1)"]','["bob (2)"]','{"carol":2}','[]',
               '[{"chat_id":"-100","user_id":"3","username":"carol","first_name":"Carol","last_name":"C",
               "timestamp":"2026-01-01 00:00:00"}]','visible','on')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','4','dave','going',0)"
        )
        conn.commit()
        conn.close()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        text = master_call.kwargs["text"]

        assert "[Alice A](tg://user?id=1)" in text, "hub going entry must be clickable"
        assert "[Bob B](tg://user?id=2)" in text, "hub not-going entry must be clickable"
        assert "[Carol C](tg://user?id=3)" in text, "hub waitlist entry must be clickable"
        assert "[Dave D](tg://user?id=4)" in text, "child chat's cross-referenced going entry must ALSO be clickable"

    async def test_master_clc_off_makes_every_section_plain(self, db_path):
        """The inverse - clc=off must remove links from every one of
        the same sections, not just some of them."""
        db.track_user("-100", "alice", "active", user_id="1", first_name="Alice", last_name="A")
        db.track_user("-200", "dave",  "active", user_id="4", first_name="Dave",  last_name="D")

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'["alice (1)"]','[]','{}','[]','off')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','4','dave','going',0)"
        )
        conn.commit()
        conn.close()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        text = master_call.kwargs["text"]

        assert "tg://user?id=" not in text, "clc=off must produce zero clickable links anywhere in the master post"
        assert "Alice A" in text and "Dave D" in text, "names must still be shown, just as plain text"

    async def test_child_own_post_every_section_is_clickable(self, db_path):
        """The child chat's OWN separate post (not the master's
        cross-reference) must also be fully clickable when its
        effective clickability (inherited from the event, since no
        per-share override here) is on."""
        db.track_user("-200", "eve",   "active", user_id="5", first_name="Eve",   last_name="E")
        db.track_user("-200", "frank", "active", user_id="6", first_name="Frank", last_name="F")

        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, clickability)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]','on')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','5','eve','going',0)"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','6','frank','notgoing',0)"
        )
        conn.commit()
        conn.close()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Child Group"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        child_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200)
        text = child_call.kwargs["text"]

        assert "[Eve E](tg://user?id=5)" in text, "child's own going entry must be clickable"
        assert "[Frank F](tg://user?id=6)" in text, "child's own not-going entry must be clickable"

class TestShareeventRegistryDecorator:
    """CRITICAL regression test: @register_hub_command("shareevent") was
    found accidentally left on parse_shareevent_args (a plain helper
    function with an incompatible signature) instead of the actual
    shareevent command handler - a leftover mistake from an earlier
    session's extraction of parse_shareevent_args out of shareevent's
    own body. This broke /shareevent specifically when invoked from a
    DM (the group-picker replay flow looks up
    HUB_COMMAND_REGISTRY["shareevent"] and would have gotten the wrong
    function). Direct in-group /shareevent was unaffected (routed via
    the separate CommandHandler registration in main.py), which is
    exactly why 500+ passing tests never caught this - none of them
    exercise the DM-replay registry lookup path."""

    def test_registry_holds_the_real_async_shareevent_function(self):
        registered = hub_resolver.HUB_COMMAND_REGISTRY.get("shareevent")
        assert registered is handlers.shareevent
        assert asyncio.iscoroutinefunction(registered)

    def test_registry_does_not_hold_the_parser_helper(self):
        registered = hub_resolver.HUB_COMMAND_REGISTRY.get("shareevent")
        assert registered is not handlers.parse_shareevent_args

class TestNeweventInlineFlagsToggle:
    """New feature: instead of only navigating away to the Event
    Lifecycle section, the main /help screen now has a "More"/"Less"
    toggle button that expands/collapses the /newevent+/editevent flag
    details INLINE, in the same message, via edit_message_text - the
    exact same "edit this message in place" mechanism already used for
    section navigation elsewhere in /help."""

    async def test_collapsed_state_shows_more_button_and_short_text(self, db_path):
        chat = make_chat(chat_id=-1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await help_system.help_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        kb = msg.reply_text.call_args.kwargs.get("reply_markup") or msg.reply_text.call_args.args[-1]
        more_btn = next(b for row in kb.inline_keyboard for b in row if "MORE" in b.text)
        assert more_btn.callback_data == "help_expand_newevent"
        assert "Event Lifecycle" in text
        assert "\\-wl \\| \\-waitlist" not in text  # detailed flag text not inline yet

    async def test_expand_toggle_shows_full_flags_inline(self, db_path):
        chat = make_chat(chat_id=-1)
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
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        less_btn = next(b for row in kb.inline_keyboard for b in row if "Hide Flags" in b.text)
        assert less_btn.callback_data == "help_collapse_newevent"
        assert "\\-wl \\| \\-waitlist" in text
        assert "Defaults:" in text

    async def test_collapse_toggle_returns_to_short_form(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_collapse_newevent"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query
        ctx = make_context()

        await help_system.help_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        more_btn = next(b for row in kb.inline_keyboard for b in row if "MORE" in b.text)
        assert more_btn.callback_data == "help_expand_newevent"
        assert "Event Lifecycle" in text
        assert "\\-wl \\| \\-waitlist" not in text

    async def test_full_round_trip_returns_byte_identical_text(self, db_path):
        """Expanding then collapsing must return the EXACT original text,
        not a close approximation - proves no state leaks between calls."""
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)

        msg1 = make_message(chat=chat)
        upd1 = make_update(chat=chat, message=msg1)
        ctx1 = make_context()
        await help_system.help_command(upd1, ctx1)
        original_text = msg1.reply_text.call_args.args[0]

        msg2 = make_message(chat=chat)
        query1 = MagicMock()
        query1.data = "help_expand_newevent"
        query1.message = msg2
        query1.answer = AsyncMock()
        query1.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query1
        await help_system.help_callback_handler(upd2, make_context())

        msg3 = make_message(chat=chat)
        query2 = MagicMock()
        query2.data = "help_collapse_newevent"
        query2.message = msg3
        query2.answer = AsyncMock()
        query2.edit_message_text = AsyncMock()
        upd3 = make_update(chat=chat, user=user, message=msg3)
        upd3.callback_query = query2
        await help_system.help_callback_handler(upd3, make_context())

        collapsed_again_text = query2.edit_message_text.call_args.args[0]
        assert collapsed_again_text == original_text

    async def test_lifecycle_no_longer_duplicates_flag_content(self, db_path):
        """Item 1 reverted the earlier duplication: Event Lifecycle now
        ONLY has Buttons content - flags live exclusively at /newevent's
        own location via the main screen's toggle, not duplicated here."""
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
        assert "\\-wl \\| \\-waitlist" not in text
        assert "Going / Not Going" in text

class TestShareeventAllowsAnonymousHubAdmin:
    """Item 3: /shareevent used to unconditionally block anonymous
    callers ("Remain anonymous" mode), since Telegram never reveals who
    they really are, making the usual "are you an admin of the TARGET
    chat" check impossible to run. Confirmed via research: "Remain
    Anonymous" is itself an admin-only toggle set in a group's own
    Admin Rights panel - a regular, non-admin member has no way to
    enable it, spoofed or otherwise. This means an anonymous caller is
    GUARANTEED, by Telegram's own platform enforcement, to already be a
    genuine admin of the hub they're posting in. Given that guarantee,
    the per-user target-chat check is now skipped specifically for
    anonymous callers, trusting their hub-admin status - the bot's own
    admin status in the target chat (checked separately, unconditionally,
    earlier in the flow) remains the one hard requirement either way.

    This is a narrower, more specific case than /setsub's OWN anonymous
    check (see TestOwnerOnlyCommandsGating.test_anonymous_sender_gets_an_explicit_message),
    which correctly still blocks anonymity - OWNER_USER_IDS matches
    specific individual people, not "any hub admin", so being a
    verified hub admin doesn't imply being the bot owner at all."""

    GROUP_ANONYMOUS_BOT_ID = 1087968824

    async def _make_shareevent_bot(self, caller_user_id, caller_is_target_admin):
        async def fake_get_chat_member(chat_id, user_id):
            if user_id == caller_user_id:
                return MagicMock(status="administrator" if caller_is_target_admin else "member")
            return MagicMock(status="administrator")  # the bot's own admin status in target

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(type="supergroup", title="Target Group"))
        bot.get_chat_member = AsyncMock(side_effect=fake_get_chat_member)
        bot.send_message = AsyncMock(return_value=MagicMock(message_id=999))
        return bot

    async def test_anonymous_caller_share_succeeds(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = await self._make_shareevent_bot(self.GROUP_ANONYMOUS_BOT_ID, caller_is_target_admin=False)
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=self.GROUP_ANONYMOUS_BOT_ID)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute("SELECT * FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row is not None
        sent_texts = [c.kwargs.get("text", "") for c in bot.send_message.call_args_list]
        assert not any("Remain anonymous" in t for t in sent_texts)

    async def test_non_anonymous_non_admin_caller_still_blocked(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = await self._make_shareevent_bot(42, caller_is_target_admin=False)
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=42)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute("SELECT * FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row is None
        sent_texts = [c.kwargs.get("text", "") for c in bot.send_message.call_args_list]
        assert any("admin rights in the target chat" in t for t in sent_texts)

    async def test_non_anonymous_admin_caller_still_works_normally(self, db_path):
        """Confirms the fix didn't accidentally change anything about
        the NORMAL, already-working case: a real, identifiable person
        who genuinely IS an admin of the target chat."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = await self._make_shareevent_bot(42, caller_is_target_admin=True)
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=42)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["-200"])

        await handlers.shareevent(upd, ctx)

        row = conn.execute("SELECT * FROM event_shares WHERE chat_id='-200'").fetchone()
        assert row is not None

class TestNotifyPingsGroupNotCaller:
    """Real bug found: /notify's actual ping used reply_text, meaning if
    called from a DM, the ping (with mentions of pending people) would
    land in the DM instead of the group where those people actually
    are - defeating the entire purpose of the command. Fixed to always
    send the ping to the resolved hub chat_id via send_message, with a
    brief confirmation back to the caller if they're in a DM (since
    otherwise they'd get zero feedback in their own chat)."""

    async def test_called_directly_in_group_pings_that_same_group(self, db_path):
        insert_event(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(bot=bot)

        await handlers.notify(upd, ctx)

        assert bot.send_message.call_args.kwargs["chat_id"] == "-100123"
        # No extra DM confirmation needed - the ping itself already
        # landed in the same place the command was run from.
        assert not msg.reply_text.called

    async def test_called_from_dm_pings_the_group_and_confirms_to_caller(self, db_path):
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100','alice','1','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        chat_dm = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat_dm)
        upd = make_update(chat=chat_dm, user=user, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data = {"selected_hub_chat_id": "-100"}

        await handlers.notify(upd, ctx)

        # The real ping goes to the GROUP, not the DM
        assert bot.send_message.call_args.kwargs["chat_id"] == "-100"
        assert "alice" in bot.send_message.call_args.kwargs["text"]
        # The caller still gets SOME feedback in their own DM
        assert msg.reply_text.called
        assert "Pinged" in msg.reply_text.call_args.args[0]
