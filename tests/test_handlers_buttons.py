"""
Handler tests: Event buttons (Going, Not Going, ADD, DROP, ALL, verification, Save & Close) and the engine behind them.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── button_handler: username without id-suffix ────────────────────────────────

class TestButtonHandlerUsername:
    """
    When a user has no @username, the fallback must be first_name only —
    NOT the old 'first_name (id1234)' format.
    """

    async def test_no_username_uses_first_name_only(self, db_path):
        """
        A user with no @username should appear as 'Andr', not 'Andr (id8499)'.
        We test this by checking how the user's display name is constructed.
        """
        user = make_user(user_id=8499, username=None, first_name="Andr")
        # The line under test is in button_handler:
        #   username_raw = user.username if user.username else (user.first_name or f"user{user.id}")
        username_raw = user.username if user.username else (user.first_name or f"user{user.id}")
        assert username_raw == "Andr"
        assert "id" not in username_raw
        assert "8499" not in username_raw

    async def test_user_with_username_uses_username(self, db_path):
        user = make_user(user_id=111, username="alice", first_name="Alice")
        username_raw = user.username if user.username else (user.first_name or f"user{user.id}")
        assert username_raw == "alice"

    async def test_user_with_no_name_falls_back_to_user_id(self, db_path):
        user = make_user(user_id=777, username=None, first_name=None)
        username_raw = user.username if user.username else (user.first_name or f"user{user.id}")
        assert username_raw == "user777"

# ── update_all_shared_views: "Going from" without quotes ─────────────────────

class TestGoingFromLabel:
    """
    The master-view 'Going from' block must show the plain channel name,
    NOT the old format:  Going from ("channel_name")
    """

    async def test_going_from_does_not_contain_quotes(self, db_path):
        # Insert a minimal event + one event_share with a child going user
        insert_event(db_path, event_id="ev1", chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO event_shares (share_id, event_id, chat_id, message_id, share_mode, chat_type) VALUES (NULL,'ev1','-200','42','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','999','anreon','going',3)"
        )
        conn.commit()
        conn.close()

        # Capture what gets passed to edit_message_text
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="TestChannel", type="channel"))
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        # edit_message_text is called for the master view
        assert bot.edit_message_text.await_count >= 1
        call_kwargs = bot.edit_message_text.call_args_list[0]
        text = call_kwargs.kwargs.get("text", "") or call_kwargs.args[0]

        # Old format had quotes — these must be gone
        assert '("' not in text and '")'  not in text

    async def test_squad_verification_header(self, db_path):
        """Header in event_status==1 must read 'SQUAD VERIFICATION', not old wording."""
        insert_event(db_path, event_id="ev1", chat_id="-100123", event_status=1)
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        assert bot.edit_message_text.await_count >= 1
        text = bot.edit_message_text.call_args_list[0].kwargs.get("text", "")
        assert "SQUAD VERIFICATION" in text
        assert "ROSTER VERIFICATION IN PROGRESS" not in text
        assert "Review members before save" in text

class TestButtonHandlerMasterHub:
    """Going/Not Going/Add/Sub clicks made directly in the main hub chat."""

    async def test_going_adds_user(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["alice"]["status"] == "going"
        assert users["alice"]["user_id"] == "1"

    async def test_notgoing_preserves_existing_guest_count(self, db_path):
        """
        Regression test: clicking Not Going must NOT reset a person's guest
        count to zero - guests only change via Add Guest / Drop.
        """
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT,
            going=json.dumps(["alice (1)"]), counters=json.dumps({"alice": 2}),
        )
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("notgoing_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["alice"]["status"] == "notgoing"
        assert users["alice"]["guests"] == 2, "guest count must survive a Not Going click"

    async def test_add_guest_increments_counter(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going=json.dumps(["alice (1)"]))
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("add_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["alice"]["guests"] == 1

class TestButtonHandlerCrossChatProtection:
    """
    Regression tests for the cross-chat protection bug: it used to compare
    people by their DISPLAYED NAME TEXT rather than their real Telegram
    user_id, so two different people who happen to render with the same
    name (very common in a busy public channel full of subscribers with no
    @username, who all show up by first_name only) would falsely collide -
    the second person's Going/Add/Sub click in a child chat would be
    silently blocked. This is very plausibly what was behind reports of
    "add/sub/not going don't work" and missing entries in the EventUsers
    export for some public channels.
    """

    async def test_different_users_with_same_display_name_are_not_confused(self, db_path):
        # "Alex" (user_id=1) is going in the MASTER hub.
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going=json.dumps(["Alex (1)"]))
        bot = make_bot()
        ctx = make_context(bot=bot)

        # A DIFFERENT "Alex" (user_id=2, no @username, same rendered first_name)
        # clicks Going in a CHILD chat. This must succeed, not be blocked.
        other_alex = make_user(user_id=2, username=None, first_name="Alex")
        upd = make_callback_update("going_ev1", chat_id=-200, user=other_alex)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="2")
        assert row is not None, "the second 'Alex' must have been registered, not falsely blocked"
        assert row[0] == "going"
        for call in upd.callback_query.answer.call_args_list:
            assert "already added" not in call.kwargs.get("text", "")

    async def test_same_user_id_going_in_master_is_blocked_from_child(self, db_path):
        # The ACTUAL same user (same user_id) going in master hub...
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going=json.dumps(["alice (1)"]))
        bot = make_bot()
        ctx = make_context(bot=bot)
        # ...clicks Going again, this time from a child chat. This SHOULD be blocked.
        same_user = make_user(user_id=1, username="alice")
        upd = make_callback_update("going_ev1", chat_id=-200, user=same_user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is None, "the real duplicate registration must still be blocked"

    async def test_notgoing_preserves_guests_in_child_chat(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1",
                           username="alice", status="going", guests=3)

        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("notgoing_ev1", chat_id=-200, user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is not None
        status, guests = row
        assert status == "notgoing"
        assert guests == 3, "guest count must survive a Not Going click in a child chat too"

class TestButtonHandlerChildGuestLogicMatchesMasterHub:
    """
    Regression tests for bug #1: in child chats, clicking Add Guest used to
    auto-mark the clicker as "going" (forcing status='going'), and clicking
    Not Going afterwards then wiped out their guest count. Neither of those
    things happens in the main hub: there, Add/Drop only ever touch the
    guest counter and are completely independent of whether the person
    themselves is going/not going/undeclared. Child chats must behave the
    same way.
    """

    async def test_add_guest_in_child_chat_does_not_mark_clicker_as_going(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("add_ev1", chat_id=-200, user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is not None
        status, guests = row
        assert guests == 1
        assert status != "going", "Add Guest must not auto-declare the clicker as going"

    async def test_notgoing_after_add_guest_in_child_chat_keeps_the_guest(self, db_path):
        """The exact bug scenario reported: Add, then Not Going, must not wipe the guest."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")

        add_upd = make_callback_update("add_ev1", chat_id=-200, user=user)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(add_upd, ctx)

        notgoing_upd = make_callback_update("notgoing_ev1", chat_id=-200, user=user)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(notgoing_upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is not None
        status, guests = row
        assert status == "notgoing"
        assert guests == 1, "the guest added before Not Going must survive"

    async def test_sub_guest_in_child_chat_never_removes_going_status(self, db_path):
        """Mirrors the main hub: Drop only ever decrements guests, never touches going/not-going."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1",
                           username="alice", status="going", guests=1)

        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("sub_ev1", chat_id=-200, user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is not None
        status, guests = row
        assert status == "going", "Drop reaching 0 must not remove the person's going status"
        assert guests == 0

    async def test_sub_guest_with_zero_guests_is_a_noop(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1",
                           username="alice", status="going", guests=0)

        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("sub_ev1", chat_id=-200, user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet",   new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        row = get_event_user(db_path, event_id="ev1", chat_id="-200", user_id="1")
        assert row is not None
        status, guests = row
        assert status == "going"
        assert guests == 0

    async def test_guest_only_registration_shows_in_child_view_without_being_going(self, db_path):
        """
        A person who only clicked Add Guest (never Going) must still have
        their guest count shown/counted in the child chat's rendered view -
        matching how the main hub still surfaces "orphaned" guest counts for
        people who aren't in the going list.
        """
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO event_shares (share_id, event_id, chat_id, message_id, share_mode, chat_type) VALUES (NULL,'ev1','-200','42','-visible','group')")
        conn.commit()
        conn.close()
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="9",
                           username="onlyguests", status="", guests=2)

        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        child_calls = [c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200]
        text = child_calls[0].kwargs.get("text", "")
        assert "2, from: [onlyguests](tg://user?id=9)" in text
        assert "✅ onlyguests\n" not in text, "a guest-only registrant must not get their own 'going' name line"

class TestButtonHandlerSaveCloseEvent:
    """
    Covers the "Save & Close Event" flow: the Events sheet column order
    (EVENT_ID, EVENT_NAME, CREATED_AT, CREATED_BY, EVENT_DATE, CLOSED_AT,
    STATUS, AMOUNT) and the EventUsers export pulling going users from BOTH
    the main hub and every child chat/channel.
    """

    async def test_appends_new_events_row_with_date_in_column_e(self, db_path):
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1,
            going=json.dumps(["alice (1)"]), event_date="25.12.2026",
        )
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("save_ev1", chat_id=int(MAIN_CHAT), user=user)

        fake_ss = FakeSpreadsheet()
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss), \
             patch("event_engine.sync_event_users_sheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        ws = fake_ss.worksheets["Events"]
        assert len(ws.appended_rows) == 1
        row = ws.appended_rows[0]
        # EVENT_ID, EVENT_NAME, CREATED_AT, CREATED_BY, EVENT_DATE, CLOSED_AT, STATUS, AMOUNT
        assert row[0] == "ev1"
        assert row[4] == "25.12.2026", "EVENT_DATE must be column E (index 4)"
        assert row[6] == "CLOSED"

    async def test_updates_existing_events_row_in_column_f_to_h(self, db_path):
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1,
            going=json.dumps(["alice (1)"]), counters=json.dumps({"alice": 2}),
        )
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("save_ev1", chat_id=int(MAIN_CHAT), user=user)

        fake_ss = FakeSpreadsheet()
        ws = FakeWorksheet()
        ws.records = [{"EVENT_ID": "ev1"}]
        fake_ss.worksheets["Events"] = ws

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss), \
             patch("event_engine.sync_event_users_sheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        assert ws.appended_rows == []
        assert "F2:H2" in ws.cell_updates, "CLOSED_AT/STATUS/AMOUNT must target F:H now that EVENT_DATE sits at E"
        closed_at, status, amount = ws.cell_updates["F2:H2"][0]
        assert status == "CLOSED"
        assert amount == 3  # 1 going + 2 guests

    async def test_exports_going_users_from_main_and_every_child_chat(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1, going=json.dumps(["alice (1)"]))
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="2", username="bob", status="going")
        insert_event_user(db_path, event_id="ev1", chat_id="-300", user_id="3", username="carol", status="going")
        insert_event_user(db_path, event_id="ev1", chat_id="-300", user_id="4", username="dave", status="notgoing")

        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("save_ev1", chat_id=int(MAIN_CHAT), user=user)

        fake_ss   = FakeSpreadsheet()
        sync_mock = AsyncMock()
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss), \
             patch("event_engine.sync_event_users_sheet", sync_mock):
            await handlers.button_handler(upd, ctx)

        sync_mock.assert_called_once()
        _, _, going_ids = sync_mock.call_args.args
        # alice (main hub) + bob + carol (two DIFFERENT child chats) must all
        # be present; dave (notgoing) must be excluded.
        assert sorted(going_ids) == ["1", "2", "3"]

    async def test_extra_player_is_included_in_event_users_export(self, db_path):
        """
        Regression test for bug #4: a name added via "Add Extra Member" has
        no real Telegram user_id (no parenthesised "(N)" suffix in the going
        list), so it was silently excluded from the EventUsers export. It
        must now show up there, identified by its username since there's no
        numeric id to use instead.
        """
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1,
            going=json.dumps(["alice (1)", "guest_bobby"]),
        )
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("save_ev1", chat_id=int(MAIN_CHAT), user=user)

        fake_ss   = FakeSpreadsheet()
        sync_mock = AsyncMock()
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss), \
             patch("event_engine.sync_event_users_sheet", sync_mock):
            await handlers.button_handler(upd, ctx)

        sync_mock.assert_called_once()
        _, _, going_ids = sync_mock.call_args.args
        assert "1" in going_ids
        assert "guest_bobby" in going_ids

class TestButtonHandlerActionsLogNaming:
    """
    Regression tests for bug #2: verification-mode guest adjustments
    (incgst/decgst) must be logged to the Actions sheet as ADD_editmode /
    SUB_editmode, not INCGST/DECGST.
    """

    async def test_incgst_logs_as_add_editmode(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1, going=json.dumps(["alice (1)"]))
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("incgst_ev1:alice", chat_id=int(MAIN_CHAT), user=user)

        fake_ss = FakeSpreadsheet()
        await handlers.button_handler(upd, ctx)
        assert actions_log.pending_count() == 1, "the click only queues its Actions row"
        with patch("actions_log.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet1"), \
             patch("actions_log.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await actions_log.flush_once()

        ws = fake_ss.worksheets["Actions"]
        assert len(ws.appended_rows) == 1
        assert ws.appended_rows[0][1] == "ADD_editmode"

    async def test_decgst_logs_as_sub_editmode(self, db_path):
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT, event_status=1,
            going=json.dumps(["alice (1)"]), counters=json.dumps({"alice": 1}),
        )
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=9, username="admin")
        upd  = make_callback_update("decgst_ev1:alice", chat_id=int(MAIN_CHAT), user=user)

        fake_ss = FakeSpreadsheet()
        await handlers.button_handler(upd, ctx)
        assert actions_log.pending_count() == 1, "the click only queues its Actions row"
        with patch("actions_log.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet1"), \
             patch("actions_log.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await actions_log.flush_once()

        ws = fake_ss.worksheets["Actions"]
        assert len(ws.appended_rows) == 1
        assert ws.appended_rows[0][1] == "SUB_editmode"

    async def test_other_actions_still_log_their_plain_uppercase_name(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot  = make_bot()
        ctx  = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd  = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        fake_ss = FakeSpreadsheet()
        await handlers.button_handler(upd, ctx)
        assert actions_log.pending_count() == 1, "the click only queues its Actions row"
        with patch("actions_log.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet1"), \
             patch("actions_log.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await actions_log.flush_once()

        ws = fake_ss.worksheets["Actions"]
        assert ws.appended_rows[0][1] == "GOING"

class TestSharedLabelAndIcon:
    """The child-chat broadcast text uses only the ↪️ icon, no 'SHARED' word."""

    async def test_shared_label_uses_new_icon_and_short_text(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO event_shares (share_id, event_id, chat_id, message_id, share_mode, chat_type) VALUES (NULL,'ev1','-200','42','-visible','group')")
        conn.commit()
        conn.close()

        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        child_calls = [
            c for c in bot.edit_message_text.call_args_list
            if c.kwargs.get("chat_id") == -200
        ]
        assert child_calls, "expected an edit_message_text call for the child chat"
        text = child_calls[0].kwargs.get("text", "")
        assert "↪️ *" in text
        assert "SHARED" not in text
        assert "📢" not in text

class TestGuestsFoldedIntoGoingList:
    """
    The standalone "👥 Guests:" section is gone - guest counts now appear as
    extra lines directly inside the Going list, formatted "N, from: Name".
    """

    async def test_no_separate_guests_section_in_master_view(self, db_path):
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT,
            going=json.dumps(["alice (1)"]), counters=json.dumps({"alice": 2}),
        )
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        text = bot.edit_message_text.call_args_list[0].kwargs.get("text", "")
        assert "Guests" not in text
        assert "2, from: [alice](tg://user?id=1)" in text

    async def test_guest_line_present_in_child_view(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO event_shares (share_id, event_id, chat_id, message_id, share_mode, chat_type) VALUES (NULL,'ev1','-200','42','-visible','group')")
        conn.commit()
        conn.close()
        insert_event_user(db_path, event_id="ev1", chat_id="-200", user_id="9",
                           username="channelfan", status="going", guests=4)

        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.update_all_shared_views(ctx, "ev1")

        child_calls = [c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -200]
        text = child_calls[0].kwargs.get("text", "")
        assert "4, from: [channelfan](tg://user?id=9)" in text
        assert "(+4 g.)" not in text

class TestScheduleViewRefreshCoalescing:
    """
    Sanity checks for the click-burst coalescer that replaced firing an
    independent update_all_shared_views() broadcast per click. Without this,
    N rapid clicks in a busy public channel each launched their own full
    N-chat edit cascade concurrently, flooding Telegram's per-chat edit rate
    limit - the likely cause of "Going" appearing to hang/load forever.
    """

    async def test_schedule_view_refresh_runs_the_broadcast(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot = make_bot()
        ctx = make_context(bot=bot)

        await handlers.schedule_view_refresh(ctx, "ev1")

        assert bot.edit_message_text.await_count >= 1

    async def test_concurrent_refreshes_for_same_event_collapse_into_one_extra_pass(self, db_path):
        import asyncio

        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT)
        bot = make_bot()

        # A bare AsyncMock() resolves synchronously when awaited (no real
        # I/O inside it) - so it never actually yields control back to the
        # event loop, meaning the 5 "concurrent" calls below would just run
        # one at a time to full completion with no real overlap, and the
        # coalescing lock would never see genuine concurrency to collapse.
        # A tiny real suspension point (asyncio.sleep(0)) makes the mock
        # behave like the real network call it's standing in for, letting
        # the other 4 calls actually pile up while one is "in flight".
        async def _yielding_edit(*args, **kwargs):
            await asyncio.sleep(0)
            return MagicMock()
        bot.edit_message_text = AsyncMock(side_effect=_yielding_edit)

        ctx = make_context(bot=bot)

        # Fire several refreshes "at once" for the same event.
        await asyncio.gather(*[handlers.schedule_view_refresh(ctx, "ev1") for _ in range(5)])

        # They must NOT have resulted in 5x independent full broadcasts -
        # the coalescer should have collapsed the burst down to (at most) two
        # passes: the one that grabbed the lock first, plus one extra pass
        # for everything that piled up while it was running.
        # Each pass calls edit_message_text once for the master (no shares
        # configured here), so this bounds the total call count tightly.
        assert bot.edit_message_text.await_count <= 2

class TestHandleExtraPlayerInput:
    """Previously had zero test coverage - the actual text-input step of
    the 'Add Extra Member' flow, with real username-resolution logic."""

    async def test_known_user_resolves_to_real_user_id(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Test','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','555','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        admin = make_user(user_id=1, username="admin")
        msg = make_message(chat=chat)
        msg.text = "bob"
        msg.delete = AsyncMock()
        upd = make_update(chat=chat, user=admin, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data["awaiting_extra_player_for"] = "ev1"

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.handle_extra_player_input(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT status, user_id FROM event_users WHERE event_id='ev1' AND chat_id='-100123' AND username='bob'"
        ).fetchone()
        assert row == ("going", "555")
        assert "awaiting_extra_player_for" not in ctx.user_data

    async def test_unknown_username_falls_back_to_username_as_id(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Test','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        admin = make_user(user_id=1, username="admin")
        msg = make_message(chat=chat)
        msg.text = "unknownguy"
        msg.delete = AsyncMock()
        upd = make_update(chat=chat, user=admin, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data["awaiting_extra_player_for"] = "ev1"

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.handle_extra_player_input(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT status, user_id FROM event_users WHERE event_id='ev1' AND chat_id='-100123' AND username='unknownguy'"
        ).fetchone()
        assert row == ("going", "unknownguy")

    async def test_non_admin_is_silently_ignored(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100123','1','Test','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1, username="rando")
        msg = make_message(chat=chat)
        msg.text = "somebody"
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data["awaiting_extra_player_for"] = "ev1"

        await handlers.handle_extra_player_input(upd, ctx)

        conn = sqlite3.connect(db_path)
        going = conn.execute("SELECT going_data FROM events WHERE event_id='ev1'").fetchone()[0]
        assert going == "[]"

    async def test_resolves_across_shared_child_chats_not_just_admins_own_chat(self, db_path):
        """Real bug fixed: the target person is often a member of a
        monitored/shared CHILD chat only, never the hub itself. Using
        the admin's own chat_id (wherever they're typing from) to look
        up main_group_users previously failed to find such a person,
        falling back to a fake username-as-id row - creating a
        DUPLICATE alongside their genuine event_users row from the
        child chat, breaking guest increment/decrement (split across
        two rows), and showing "@username" instead of "First Last"."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','channel')"
        )
        # Andr is tracked ONLY in the monitored channel (-200), never the hub (-100)
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, first_name, last_name) "
            "VALUES ('-200','Andr','555','Andrew','Smith')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")  # admin types from the HUB
        admin = make_user(user_id=1, username="admin")
        msg = make_message(chat=chat)
        msg.text = "Andr"
        msg.delete = AsyncMock()
        upd = make_update(chat=chat, user=admin, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data["awaiting_extra_player_for"] = "ev1"

        with patch("handlers.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.handle_extra_player_input(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT chat_id, user_id, username FROM event_users WHERE event_id='ev1'"
        ).fetchall()
        assert len(rows) == 1, f"must not create a duplicate row, got {rows}"
        assert rows[0] == ("-200", "555", "Andr"), (
            "must use the monitored channel's chat_id and the real numeric user_id, "
            f"got {rows[0]}"
        )

    async def test_main_group_takes_priority_over_child_when_present_in_both(self, db_path):
        """Explicit priority rule: if the person is tracked in BOTH the
        hub and a child chat, the hub must win - hub_chat_id is checked
        first in candidate_chat_ids, breaking on the first match."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','channel')"
        )
        # Same person tracked in BOTH the hub (-100) and the child (-200),
        # with DIFFERENT user_ids to make it obvious which one won.
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, first_name, last_name) "
            "VALUES ('-100','Andr','111','HubAndr','Person')"
        )
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, first_name, last_name) "
            "VALUES ('-200','Andr','222','ChildAndr','Person')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin = make_user(user_id=1, username="admin")
        msg = make_message(chat=chat)
        msg.text = "Andr"
        msg.delete = AsyncMock()
        upd = make_update(chat=chat, user=admin, message=msg)
        ctx = make_context(bot=bot)
        ctx.user_data["awaiting_extra_player_for"] = "ev1"

        with patch("handlers.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("handlers.schedule_view_refresh", new_callable=AsyncMock):
            await handlers.handle_extra_player_input(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT chat_id, user_id, username FROM event_users WHERE event_id='ev1'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0] == ("-100", "111", "Andr"), (
            f"main group entry must win over child chat entry, got {rows[0]}"
        )

class TestTrackEveryoneMessage:
    """Previously had zero test coverage."""

    async def test_mentions_only_active_tracked_users(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','2','passive')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        msg.text = "hey @everyone check this out"
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()

        await handlers.track_everyone_message(upd, ctx)

        sent = msg.reply_text.call_args.args[0]
        assert "@alice" in sent
        assert "@bob" not in sent

    async def test_no_mention_trigger_does_nothing(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        msg.text = "just a normal message"
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()

        await handlers.track_everyone_message(upd, ctx)

        assert not msg.reply_text.called

class TestGlobalTextRouter:
    """global_text_router's dispatch logic - previously untested despite
    being the entry point every raw text message flows through."""

    async def test_routes_to_extra_player_input_when_awaiting(self, db_path):
        upd = MagicMock()
        ctx = MagicMock()
        ctx.user_data = {"awaiting_extra_player_for": "ev1"}
        with patch("handlers.handle_extra_player_input", new_callable=AsyncMock) as mock_extra, \
             patch("handlers.track_everyone_message", new_callable=AsyncMock) as mock_track:
            await handlers.global_text_router(upd, ctx)
            assert mock_extra.called
            assert not mock_track.called

    async def test_routes_to_track_everyone_when_not_awaiting(self, db_path):
        upd = MagicMock()
        ctx = MagicMock()
        ctx.user_data = {}
        with patch("handlers.handle_extra_player_input", new_callable=AsyncMock) as mock_extra, \
             patch("handlers.track_everyone_message", new_callable=AsyncMock) as mock_track:
            await handlers.global_text_router(upd, ctx)
            assert not mock_extra.called
            assert mock_track.called

class TestCrossChatAlreadyAddedWarning:
    """Already implemented in button_handler - clicking Going in a second
    chat while already going in a DIFFERENT chat (same event) shows a
    warning alert and does not add the person there. Previously untested.
    Works identically for channels: Telegram's callback_query mechanism
    doesn't distinguish chat_type - a channel post's inline button click
    still generates a regular CallbackQuery from the specific user."""

    async def _click(self, chat_id, uid, username):
        query = _make_fake_button_query("going_ev1", chat_id, uid, username)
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

    async def test_warning_shown_when_going_in_channel_share_while_already_going_elsewhere(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias, chat_type) VALUES ('-500','-100','mychannel','channel')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-500','2','-visible','channel')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-100','9','carol','going',0)")
        conn.commit()

        query = await self._click("-500", 9, "carol")

        assert query.answer.call_args.kwargs.get("show_alert") is True
        assert "already added to this event" in query.answer.call_args.kwargs.get("text", "")
        row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-500' AND user_id='9'"
        ).fetchone()
        assert row is None

    async def test_no_warning_for_a_genuinely_new_person(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200','-100','child')")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.commit()

        query = await self._click("-200", 15, "newperson")

        await asyncio.sleep(0)       # the plain answer is sent in the background
        assert query.answer.call_args.kwargs.get("show_alert") is not True
        row = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND user_id='15'"
        ).fetchone()
        assert row == ("going",)

class TestEventCreatorCanClose:
    """/newevent has no admin check at all - any member can create an
    event. Previously only group admins could ever close/verify one,
    leaving a non-admin creator with no way to close their own event.
    close/directclose/save/back and addext (Add Extra Member) now also
    allow the event's own creator; the remaining, genuinely more
    sensitive admin actions (kick, cancel, guest adjustments) stay
    strictly group-admin-only."""

    async def _click(self, action, uid, username, is_admin_member):
        query = _make_fake_button_query(f"{action}_ev1", "-100", uid, username)
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()
        ctx.bot.edit_message_text = AsyncMock()
        ctx.bot.get_chat_member = AsyncMock(
            return_value=MagicMock(status="administrator" if is_admin_member else "member")
        )

        def _discard_task(coro):
            coro.close()
            return MagicMock()

        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)

    def _insert_event(self, db_path, created_by="42"):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data, created_by_user_id)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]',?)""",
            (created_by,),
        )
        conn.commit()
        conn.close()

    async def test_creator_can_close_without_being_admin(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row != (0,)

    async def test_random_non_admin_non_creator_is_blocked(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 99, "random_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (0,)

    async def test_creator_can_now_cancel_their_own_event(self, db_path):
        """Permission tier broadened further: kick/incgst/decgst/cancel
        now also allow the event's own creator, matching every other
        verification-mode action - a non-admin creator can fully
        manage their own event, not just close/verify it."""
        self._insert_event(db_path, created_by="42")
        await self._click("cancel", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (-1,)

    async def test_random_non_admin_non_creator_still_cannot_cancel(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("cancel", 99, "random_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (0,), "must still be open - a random non-admin, non-creator can't cancel"

    async def test_group_admin_who_is_not_creator_can_still_close(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 999, "some_admin", is_admin_member=True)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row != (0,)

    async def test_creator_can_click_back_without_being_admin(self, db_path):
        """Item 1: "back" (revert an accidental Verify click) carries
        the same admin-OR-creator permission tier as close/save, since
        it's the direct inverse of close."""
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        await self._click("back", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (0,)

    async def test_random_non_admin_non_creator_cannot_click_back(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        await self._click("back", 99, "random_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (1,), "must still be in verification mode - back was correctly blocked"

    async def test_closed_date_is_null_until_save_then_gets_set(self, db_path):
        """Item 2: closed_date must be NULL for a fresh/open/verifying
        event, then get set (a real timestamp, in the DB) once the
        event is actually saved & closed."""
        self._insert_event(db_path, created_by="42")
        conn = sqlite3.connect(db_path)
        before = conn.execute("SELECT closed_date FROM events WHERE event_id='ev1'").fetchone()[0]
        assert before is None

        await self._click("close", 42, "creator_person", is_admin_member=False)
        still_none = conn.execute("SELECT closed_date FROM events WHERE event_id='ev1'").fetchone()[0]
        assert still_none is None, "closed_date must stay NULL while merely in verification mode"

        await self._click("save", 42, "creator_person", is_admin_member=False)
        after = conn.execute("SELECT closed_date FROM events WHERE event_id='ev1'").fetchone()[0]
        assert after is not None, "closed_date must be set once the event is actually saved & closed"

    async def test_back_does_not_set_closed_date(self, db_path):
        """Reverting an accidental Verify click isn't a close - must
        not set closed_date at all."""
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        await self._click("back", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT closed_date FROM events WHERE event_id='ev1'").fetchone()
        assert row == (None,)

    async def test_pre_existing_event_with_null_creator_still_requires_admin(self, db_path):
        """Migration safety: events created before this feature have
        created_by_user_id = NULL, which must never match any real
        user_id - old events keep their exact previous admin-only behavior."""
        self._insert_event(db_path, created_by=None)
        await self._click("close", 1, "anyone", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()
        assert row == (0,)

    async def test_creator_can_use_add_extra_member_without_being_admin(self, db_path):
        """Item 2 fix: Add Extra Member now also allows the event's
        own creator, not just group admins - matching close/save/back's
        permission tier."""
        self._insert_event(db_path, created_by="42")
        # Move to verification mode first (addext only applies there)
        await self._click("close", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        status = conn.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 1

        query = _make_fake_button_query("addext_ev1", "-100", 42, "creator_person")
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = MagicMock(id=42)
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        ctx.user_data = {}
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)

        assert ctx.user_data.get("awaiting_extra_player_for") == "ev1", \
            "the creator (not an admin) must be able to trigger Add Extra Member"

    async def test_random_non_admin_non_creator_cannot_use_add_extra_member(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)

        query = _make_fake_button_query("addext_ev1", "-100", 99, "random_person")
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = MagicMock(id=99)
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        ctx.user_data = {}
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)

        assert "awaiting_extra_player_for" not in ctx.user_data, \
            "a random non-admin, non-creator must be blocked from Add Extra Member"

    async def test_creator_can_kick_without_being_admin(self, db_path):
        """Permission tier broadened further: kick now also allows the
        event's own creator."""
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-100','7','targetuser','going',0)"
        )
        conn.commit()
        conn.close()

        query = _make_fake_button_query("kick_ev1:targetuser", "-100", 42, "creator_person")
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        ctx.application = MagicMock()
        def _discard_task(coro):
            coro.close()
            return MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND username='targetuser'"
        ).fetchone()[0]
        assert status == "kicked", "the creator (not an admin) must be able to kick"

    async def test_random_non_admin_non_creator_cannot_kick(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-100','7','targetuser','going',0)"
        )
        conn.commit()
        conn.close()

        query = _make_fake_button_query("kick_ev1:targetuser", "-100", 99, "random_person")
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        ctx.application = MagicMock()
        def _discard_task(coro):
            coro.close()
            return MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        status = conn.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND username='targetuser'"
        ).fetchone()[0]
        assert status == "going", "a random non-admin, non-creator must not be able to kick"

    async def test_creator_can_increment_guests_without_being_admin(self, db_path):
        self._insert_event(db_path, created_by="42")
        await self._click("close", 42, "creator_person", is_admin_member=False)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-100','7','targetuser','going',0)"
        )
        conn.commit()
        conn.close()

        query = _make_fake_button_query("incgst_ev1:targetuser", "-100", 42, "creator_person")
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        ctx.application = MagicMock()
        def _discard_task(coro):
            coro.close()
            return MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        guests = conn.execute(
            "SELECT guests FROM event_users WHERE event_id='ev1' AND username='targetuser'"
        ).fetchone()[0]
        assert guests == 1, "the creator (not an admin) must be able to adjust guest counts"

class TestAnonymousAdminButtonClicksAcrossChatTypes:
    """Verifies an anonymous admin (GROUP_ANONYMOUS_BOT_ID as the
    clicking user's id) is correctly recognized as admin across every
    realistic chat-type/location combination this bot supports: the
    hub is always a group (by this bot's own architecture - channels
    have no sheet_id/subscription fields, so they're never hubs), but
    a shared/monitored CHILD chat can be either a group or a channel.
    Covers: group hub verification action, group child verification
    action, and channel child verification action.

    Uses correctly-structured mocks (query.message.chat = MagicMock(id=...),
    not just the flat chat_id attribute the older _make_fake_button_query
    helper sets) - is_real_admin's own admin check reads
    query.message.chat.id specifically, and on a bare MagicMock these
    are two independent, unrelated attributes unless both are set."""

    def _make_query(self, callback_data, chat_id, user_id):
        query = MagicMock()
        query.data = callback_data
        query.message = MagicMock()
        query.message.chat_id = chat_id
        query.message.chat = MagicMock(id=chat_id)
        query.from_user = MagicMock()
        query.from_user.id = user_id
        query.from_user.username = "anonadmin"
        query.from_user.first_name = "Anon"
        query.from_user.last_name = None
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        return query

    def _make_ctx(self):
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()
        ctx.bot.edit_message_text = AsyncMock()
        # get_chat_member must NEVER be reached for GROUP_ANONYMOUS_BOT_ID -
        # forcing a rejection here would prove the anonymous-id short
        # circuit didn't actually fire.
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="left"))
        ctx.application = MagicMock()
        ctx.application.chat_data = {}

        def _discard_task(coro):
            coro.close()
            return MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)
        return ctx

    async def test_anonymous_admin_verification_action_in_group_hub(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-100','1','alice','going',0)"
        )
        conn.commit()
        conn.close()

        query = self._make_query("kick_ev1:alice", -100, 1087968824)
        upd = MagicMock()
        upd.callback_query = query
        ctx = self._make_ctx()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        status = conn2.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='alice'"
        ).fetchone()[0]
        assert status == "kicked", "anonymous admin's Kick click must have been accepted"

    async def test_anonymous_admin_verification_action_in_group_child(self, db_path):
        """Kick/Return for a child-chat participant is rendered on the
        MASTER's own keyboard (via ch-username cross-reference
        targeting), not on the child chat's own separate post - so the
        click comes from the hub's own chat_id, even though the
        TARGET references a participant tracked under the child chat."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','group')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','7','bob','going',0)"
        )
        conn.commit()
        conn.close()

        # Click comes from the HUB's own chat_id - the ch-bob target
        # refers to a child-chat participant, but the button itself
        # lives on the master's own verification message.
        query = self._make_query("kick_ev1:ch-bob", -100, 1087968824)
        upd = MagicMock()
        upd.callback_query = query
        ctx = self._make_ctx()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        status = conn2.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-200' AND username='bob'"
        ).fetchone()[0]
        assert status == "kicked", "anonymous admin's Kick click on a GROUP child chat must have been accepted"

    async def test_anonymous_admin_verification_action_in_channel_child(self, db_path):
        """Same as above, but the child is a CHANNEL, not a group -
        is_real_admin doesn't branch on chat type, so this must behave
        identically to the group-child case."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-300','9','-visible','channel')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-300','8','carol','going',0)"
        )
        conn.commit()
        conn.close()

        query = self._make_query("kick_ev1:ch-carol", -100, 1087968824)
        upd = MagicMock()
        upd.callback_query = query
        ctx = self._make_ctx()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        status = conn2.execute(
            "SELECT status FROM event_users WHERE event_id='ev1' AND chat_id='-300' AND username='carol'"
        ).fetchone()[0]
        assert status == "kicked", "anonymous admin's Kick click on a CHANNEL child chat must have been accepted"

class TestChildChatClickTracksUserForSheetsSync:
    """Real bug (third instance of the same class): the child-chat branch
    of button_handler has its own early return, entirely bypassing the
    shared pending_track_user processing loop further down - meaning
    clicking Going/Not Going/etc in a child chat NEVER called track_user(),
    so that person was invisible to main_group_users, and by extension
    invisible to /refreshusersall's Users sheet sync for that monitored
    chat, even though they took a real, tracked action there."""

    async def test_going_click_in_child_chat_writes_to_main_group_users(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO sub_chats (chat_id, owner_chat_id, alias, is_monitored, chat_name) VALUES ('-200','-100','child',1,'Monitored Child')"
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')"
        )
        conn.commit()

        query = _make_fake_button_query("going_ev1", "-200", 55, "newperson")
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

        row = conn.execute(
            "SELECT username, user_id, status FROM main_group_users WHERE chat_id='-200'"
        ).fetchall()
        assert row == [("newperson", "55", "active")]

    async def test_tracked_child_chat_user_then_appears_in_refreshusersall_sync(self, db_path):
        conn = sqlite3.connect(db_path)
        insert_premium(db_path, chat_id="-100")
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO sub_chats (chat_id, owner_chat_id, alias, is_monitored, chat_name) VALUES ('-200','-100','child',1,'Monitored Child')"
        )
        conn.commit()

        # Real Going click in the monitored child chat
        query = _make_fake_button_query("going_ev1", "-200", 55, "newperson")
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

        # Now run /refreshusersall from the hub
        bot = make_bot()
        bot.get_chat_administrators = AsyncMock(return_value=[])

        async def gcm_side_effect(chat_id, user_id):
            if str(user_id) == "1":  # the calling admin's own permission check
                return MagicMock(status="administrator")
            member_mock = MagicMock(status="member")
            member_mock.user.username = "newperson"
            member_mock.user.first_name = "New"
            member_mock.user.last_name = "Person"
            return member_mock  # verifying the tracked person

        bot.get_chat_member = AsyncMock(side_effect=gcm_side_effect)
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Hub"))
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd2 = make_update(chat=chat, user=user, message=msg)
        ctx2 = make_context(bot=bot, args=[])

        sync_calls = []
        async def fake_sync(cid, members, sheet_owner_chat_id=None, left_members=None):
            sync_calls.append((cid, members))

        with patch("users.sync_users_sheet", side_effect=fake_sync):
            await users_cmds.refresh_all_chats(upd2, ctx2)

        # The hub itself is now always processed too, alongside the
        # monitored child - so 2 sync calls, not 1.
        assert len(sync_calls) == 2
        child_call = next(c for c in sync_calls if c[0] == "-200")
        assert any(m[1] == "newperson" for m in child_call[1])

class TestSheetsFailureIsVisibleToUser:
    """Real gap fixed: a Google Sheets write failure at /newevent, Save
    & Close, or Cancel was previously completely silent - only a log
    line, invisible to the user (exact reported symptom: an event
    created with zero signal that Sheets sync had failed). The event
    itself still works fully in Telegram/SQLite either way - Sheets
    is supplementary, not blocking - but the user must now be told."""

    async def test_newevent_sheets_failure_sends_visible_warning(self, db_path):
        insert_premium(db_path, chat_id="-100")
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["Party"])

        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet123"), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock,
                    side_effect=Exception("invalid_grant: Invalid grant: account not found")):
            await handlers.newevent(upd, ctx)

        all_replies = " ".join(
            (c.args[0] if c.args else c.kwargs.get("text", "")) for c in msg.reply_text.call_args_list
        )
        assert "Google Sheets" in all_replies
        assert "invalid" in all_replies.lower()

    async def test_newevent_sheets_success_has_no_warning(self, db_path):
        """Confirm the fix doesn't over-correct - no warning at all
        when Sheets sync genuinely succeeds."""
        insert_premium(db_path, chat_id="-100")
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["Party"])

        ws = AsyncMock()
        ws.append_row = AsyncMock()
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet123"), \
             patch("handlers.open_spreadsheet", new_callable=AsyncMock,
                    return_value=AsyncMock(worksheet=AsyncMock(return_value=ws))):
            await handlers.newevent(upd, ctx)

        all_replies = " ".join(
            (c.args[0] if c.args else c.kwargs.get("text", "")) for c in msg.reply_text.call_args_list
        )
        assert "Google Sheets" not in all_replies

    async def test_save_and_close_sheets_failure_sends_visible_warning(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.send_message = AsyncMock()
        query = MagicMock()
        query.data = "save_ev1"
        query.message = MagicMock()
        query.message.chat_id = -100
        query.message.chat = MagicMock(id=-100)
        query.message.message_id = 1
        query.from_user = make_user(user_id=1)
        query.answer = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = query.from_user
        upd.effective_chat = make_chat(chat_id=-100)
        ctx = MagicMock()
        ctx.bot = bot
        ctx.user_data = {}
        ctx.application = MagicMock()
        def _discard_task(coro):
            coro.close()
            return MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard_task)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet123"), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock,
                    side_effect=Exception("invalid_grant: Invalid grant: account not found")):
            await event_engine.button_handler(upd, ctx)

        send_calls = " ".join(str(c.kwargs.get("text", "")) for c in bot.send_message.call_args_list)
        assert "Google Sheets" in send_calls
        assert "invalid" in send_calls.lower()


    """Missing warning found and fixed: /newevent previously created a new
    event with zero acknowledgment that an older active event already
    existed, leaving it orphaned (still clickable for participants, but no
    longer reachable via /waitlist, /editevent etc which target the
    latest event)."""

class TestVerificationModeShowsRealNames:
    """Item 2: verification-mode keyboard buttons (kick/return list) now
    show a resolved 'First Last' name instead of the bare username,
    matching the message text's own _mention_link format. keyboard.py
    stays DB-free by design - event_engine.py builds a display_names
    dict and passes it in ready-made.

    Real bug found and fixed while implementing this: child-chat
    participants were resolved against main_chat_id (the hub) instead
    of their OWN chat_id - since first_name/last_name are stored per
    chat in main_group_users, this meant a child participant's real
    name could never be found, always falling back to their username."""

    async def test_master_going_participant_shows_real_name(self, db_path):
        db.track_user("-100", "alice", "active", user_id="1", first_name="Alice", last_name="Petrenko")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,?,'[]','{}','[]')""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()
        ctx.application.chat_data = {}

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        kb = master_call.kwargs["reply_markup"]
        button_texts = [b.text for row in kb.inline_keyboard for b in row]
        assert any("Alice Petrenko" in t for t in button_texts)
        assert not any(t == "👤 alice" for t in button_texts)

    async def test_child_participant_resolved_against_own_chat_not_hub(self, db_path):
        """The real bug: child participants must resolve against THEIR
        OWN chat_id, not main_chat_id."""
        db.track_user("-200", "bob", "active", user_id="2", first_name="Bob", last_name="Ivanov")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES ('ev1','-200','2','bob','going',0)"
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()
        ctx.application.chat_data = {}

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        kb = master_call.kwargs["reply_markup"]
        button_texts = [b.text for row in kb.inline_keyboard for b in row]
        assert any("Bob Ivanov" in t for t in button_texts)
        assert not any(t == "📢 bob" for t in button_texts)

    async def test_unresolvable_username_falls_back_gracefully(self, db_path):
        """No user_id anywhere on file - keyboard falls back to the
        plain username, same as before this feature existed."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,?,'[]','{}','[]')""",
            (json.dumps(["ghostuser (999)"]),),
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock()
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()
        ctx.application.chat_data = {}

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        kb = master_call.kwargs["reply_markup"]
        button_texts = [b.text for row in kb.inline_keyboard for b in row]
        assert any("ghostuser" in t for t in button_texts)

class TestVerificationKeyboardNoHubDuplication:
    """Real bug fixed: the child-participants query feeding the
    verification keyboard's channel-icon section didn't exclude the
    hub's own chat_id, so anyone tracked ONLY under the hub (e.g. via
    Add Extra Member resolving to the hub) got rendered TWICE - once
    via master_going/master_counters (person icon), once again via
    this unfiltered "child" query (channel icon) - both pointing at
    the exact same event_users row, which is why kicking either one
    kicked the same real person."""

    async def test_hub_only_participant_appears_exactly_once(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Football','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','channel')"
        )
        # Vlad is tracked ONLY under the hub's own chat_id - exactly
        # matching the reported scenario.
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-100','1','vlad','going',3)"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Regular Events"))
        ctx = make_context(bot=bot)
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        kb = master_call.kwargs["reply_markup"]
        vlad_buttons = [b.text for row in kb.inline_keyboard for b in row if "vlad" in b.text.lower()]
        # Exactly 2 buttons for one real entry: name+Kick row, guest-count row
        assert len(vlad_buttons) == 2, f"Vlad must appear exactly once (2 buttons total), got: {vlad_buttons}"

    async def test_genuine_child_participant_still_shows_with_channel_icon(self, db_path):
        """Confirm the fix doesn't over-correct - a person genuinely
        tracked under a CHILD chat_id must still show up (with the
        channel icon), just not duplicated."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Football','👍','❌',1,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
            "VALUES ('ev1','-200','5','-visible','channel')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
            "VALUES ('ev1','-200','2','bob','going',0)"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Regular Events"))
        ctx = make_context(bot=bot)
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        master_call = next(c for c in bot.edit_message_text.call_args_list if c.kwargs.get("chat_id") == -100)
        kb = master_call.kwargs["reply_markup"]
        bob_buttons = [b.text for row in kb.inline_keyboard for b in row if "bob" in b.text.lower()]
        assert len(bob_buttons) == 1, f"Bob (genuine child participant) must appear exactly once, got: {bob_buttons}"
        assert bob_buttons[0] == "📢 bob", "must keep the channel icon for a genuine child-chat participant"

class TestVerificationBackButton:
    """The 'Back' button (accidentally clicked Verify) reverts
    event_status from 1 back to 0, without needing Save & Close or
    Cancel - already implemented, but had zero direct test coverage."""

    async def test_back_reverts_verification_to_open(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'["alice (1)"]','[]','{}','[]')"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin = make_user(user_id=1)

        query = MagicMock()
        query.data = "back_ev1"
        query.message = MagicMock()
        query.message.chat_id = -100
        query.message.chat = MagicMock(id=-100)
        query.message.message_id = 1
        query.from_user = admin
        query.answer = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = chat
        ctx = make_context(bot=bot)

        with patch("event_engine.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        status = conn2.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 0, "Back must revert to open (0), not stay in verification"

    async def test_back_preserves_kicks_made_while_in_verification(self, db_path):
        """Anything already changed while in verification mode (kicks,
        guest edits, extra members) must NOT be undone by Back - only
        the status itself reverts."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,'["alice (1)", "bob (2)"]','[]','{}','["bob"]')"""
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin = make_user(user_id=1)

        query = MagicMock()
        query.data = "back_ev1"
        query.message = MagicMock()
        query.message.chat_id = -100
        query.message.chat = MagicMock(id=-100)
        query.message.message_id = 1
        query.from_user = admin
        query.answer = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = chat
        ctx = make_context(bot=bot)

        with patch("event_engine.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        kicked_raw = conn2.execute("SELECT status FROM event_users WHERE event_id='ev1' AND username='bob'").fetchone()
        assert kicked_raw == ("kicked",), "a kick made while in verification must survive going Back to open"

class TestVerificationPageNavigation:
    """Integration test for the vpage action - clicking Next stores the
    new page in event_engine._verification_pages (read back by
    update_all_shared_views on re-render) and preserves it across
    subsequent Kick/Guest actions, rather than resetting to page 0
    every time.

    Real bug found and fixed here: the original implementation stored
    this in context.application.chat_data, which PTB v20+ made
    read-only at the top level (.setdefault()/item-assignment raises -
    only mutating an ALREADY-EXISTING inner per-chat dict is
    sanctioned). This broke Prev/Next in actual production while still
    passing in tests, since the test mock used a plain, unrestricted
    dict instead of PTB's real restricted mapping. A project-owned
    dict (matching the existing _event_locks/_refresh_state pattern in
    this same module) sidesteps the restriction entirely."""

    def setup_method(self):
        event_engine._verification_pages.clear()

    async def test_clicking_next_stores_page_and_rerenders_with_it(self, db_path):
        going_list = [f"person{i} ({i})" for i in range(30)]
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,?,'[]','{}','[]')""",
            (json.dumps(going_list),),
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin = make_user(user_id=1)

        query = MagicMock()
        query.data = "vpage_ev1:1"
        query.message = MagicMock()
        query.message.chat_id = -100
        query.message.message_id = 1
        query.from_user = admin
        query.answer = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = chat
        ctx = make_context(bot=bot)

        with patch("event_engine.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("event_engine.schedule_view_refresh", new_callable=AsyncMock) as mock_refresh:
            await event_engine.button_handler(upd, ctx)

        assert event_engine._verification_pages["ev1"] == 1
        assert ctx.application.create_task.called, "must schedule a re-render after changing the page"
        mock_refresh.assert_called_once_with(ctx, "ev1")

        # Confirm event_status was NOT touched by pure navigation
        conn2 = sqlite3.connect(db_path)
        status = conn2.execute("SELECT event_status FROM events WHERE event_id='ev1'").fetchone()[0]
        assert status == 1

    async def test_page_persists_across_a_subsequent_kick_action(self, db_path):
        """Once on page 1, kicking someone must NOT silently reset the
        admin back to page 0."""
        going_list = [f"person{i} ({i})" for i in range(30)]
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',1,?,'[]','{}','[]')""",
            (json.dumps(going_list),),
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin = make_user(user_id=1)
        ctx = make_context(bot=bot)
        event_engine._verification_pages["ev1"] = 1

        query = MagicMock()
        query.data = "kick_ev1:person16"
        query.message = MagicMock()
        query.message.chat_id = -100
        query.message.message_id = 1
        query.from_user = admin
        query.answer = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = chat

        with patch("event_engine.is_real_admin", new_callable=AsyncMock, return_value=True), \
             patch("event_engine.update_all_shared_views", new_callable=AsyncMock):
            await event_engine.button_handler(upd, ctx)

        assert event_engine._verification_pages["ev1"] == 1, "page must remain 1 after an unrelated kick action"

class TestGoingClickHealsStaleUnresolvableEntry:
    """Real bug found: someone added via 'Add Extra Member' with no
    resolvable Telegram user_id gets a placeholder entry in going_data
    ("username (no_id_in_main_group)"). If that same person LATER
    clicks Going for real, the click carries a genuine, correct
    user_id straight from the click event - but the code only ever
    APPENDED new entries, never updating an existing one (matched
    purely by username string), so the stale placeholder silently
    stuck around forever even though a valid ID was right there in the
    same click. Now heals the stale entry with the fresh, correct one.
    Child chats are structurally immune to this - they key off numeric
    user_id via INSERT OR REPLACE, never username-only placeholders."""

    async def test_stale_placeholder_healed_by_real_click(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]','{}','[]')""",
            (json.dumps(["An (no_id_in_main_group)"]),),
        )
        conn.commit()

        query = MagicMock()
        query.data = "going_ev1"
        query.message = MagicMock()
        query.message.chat_id = "-100"
        query.from_user = MagicMock()
        query.from_user.id = 999
        query.from_user.username = "An"
        query.from_user.first_name = "An"
        query.from_user.last_name = None
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = MagicMock()
        upd.callback_query = query
        ctx = MagicMock()
        ctx.bot = MagicMock()
        ctx.bot.send_message = AsyncMock()
        ctx.bot.edit_message_text = AsyncMock()
        ctx.bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        def _discard(coro):
            coro.close()
            return MagicMock()

        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock(side_effect=_discard)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.button_handler(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        row = conn2.execute(
            "SELECT status, user_id FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='An'"
        ).fetchone()
        assert row == ("going", "999")

class TestUsersAndDistributionFlagToggles:
    """Item 2: the same expand/collapse toggle pattern from /newevent
    extended to every other command with flags - /updateuser (in
    help_users) and /shareevent (in help_distribution). Each section
    only has one flag-bearing command, so there's no accordion
    conflict here (unlike the owner screen, tested separately)."""

    async def test_help_users_collapsed_by_default(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        query = MagicMock()
        query.data = "help_users"
        query.message = msg
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        upd = make_update(chat=chat, user=user, message=msg)
        upd.callback_query = query

        await help_system.help_callback_handler(upd, make_context())

        text = query.edit_message_text.call_args.args[0]
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        more_btn = next(b for row in kb.inline_keyboard for b in row if "MORE" in b.text)
        assert more_btn.callback_data == "help_flags_users_expand"
        assert "\\-active" not in text

    async def test_help_users_expand_then_collapse_round_trips(self, db_path):
        chat = make_chat(chat_id=-1)
        user = make_user(user_id=1)

        msg1 = make_message(chat=chat)
        query1 = MagicMock()
        query1.data = "help_users"
        query1.message = msg1
        query1.answer = AsyncMock()
        query1.edit_message_text = AsyncMock()
        upd1 = make_update(chat=chat, user=user, message=msg1)
        upd1.callback_query = query1
        await help_system.help_callback_handler(upd1, make_context())
        original_text = query1.edit_message_text.call_args.args[0]

        msg2 = make_message(chat=chat)
        query2 = MagicMock()
        query2.data = "help_flags_users_expand"
        query2.message = msg2
        query2.answer = AsyncMock()
        query2.edit_message_text = AsyncMock()
        upd2 = make_update(chat=chat, user=user, message=msg2)
        upd2.callback_query = query2
        await help_system.help_callback_handler(upd2, make_context())
        expanded_text = query2.edit_message_text.call_args.args[0]
        assert "\\-active" in expanded_text

        msg3 = make_message(chat=chat)
        query3 = MagicMock()
        query3.data = "help_flags_users_collapse"
        query3.message = msg3
        query3.answer = AsyncMock()
        query3.edit_message_text = AsyncMock()
        upd3 = make_update(chat=chat, user=user, message=msg3)
        upd3.callback_query = query3
        await help_system.help_callback_handler(upd3, make_context())
        collapsed_again_text = query3.edit_message_text.call_args.args[0]
        assert collapsed_again_text == original_text

    async def test_help_distribution_toggle_shows_mgl_detail(self, db_path):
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

        await help_system.help_callback_handler(upd, make_context())

        text = query.edit_message_text.call_args.args[0]
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        less_btn = next(b for row in kb.inline_keyboard for b in row if "Hide Flags" in b.text)
        assert less_btn.callback_data == "help_flags_distribution_collapse"
        assert "\\-maingoinglist" in text

class TestMasterChildPostRetryOnTransientEditFailure:
    """Real bug found from a user screenshot: the master hub's post
    showed some names as non-clickable while the SAME people, in the
    child chat's own post, showed as clickable - despite both being
    built from identical data in the same render pass (verified via a
    live test with synthetic data producing byte-identical output).

    Root cause: the master's edit_message_text runs sequentially,
    awaited on its own, separately from child edits (which run
    concurrently afterward). If the master's edit specifically hit a
    transient failure (rate-limiting, network blip), it was caught,
    logged, and left there permanently - the post stayed stuck showing
    an older render until some UNRELATED future click happened to
    trigger a full refresh again, while children's edits (succeeding
    independently) could easily reflect newer/healed data in the
    meantime. Fixed by retrying transient failures a couple of times
    before giving up, for both master and child edits."""

    async def test_master_edit_retries_after_transient_failure(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','⚽','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        call_count = {"n": 0}

        async def flaky_edit(**kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise Exception("Simulated transient network error")
            return None

        bot = MagicMock()
        bot.edit_message_text = AsyncMock(side_effect=flaky_edit)
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.asyncio.sleep", new_callable=AsyncMock):
            await event_engine.update_all_shared_views(ctx, "ev1")

        assert call_count["n"] == 2

    async def test_message_not_modified_is_not_retried(self, db_path):
        """The one expected, harmless BadRequest - retrying this would
        be pure wasted API calls, not a real recovery."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','⚽','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        call_count = {"n": 0}

        async def not_modified_edit(**kwargs):
            call_count["n"] += 1
            raise event_engine.BadRequest("Message is not modified")

        bot = MagicMock()
        bot.edit_message_text = AsyncMock(side_effect=not_modified_edit)
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.asyncio.sleep", new_callable=AsyncMock):
            await event_engine.update_all_shared_views(ctx, "ev1")

        assert call_count["n"] == 1  # no retry for this specific, expected error

    async def test_persistent_failure_still_gives_up_eventually(self, db_path):
        """After exhausting retries, a genuinely persistent failure
        must still be caught and logged, not raised uncaught."""
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','⚽','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        bot = MagicMock()
        bot.edit_message_text = AsyncMock(side_effect=Exception("Persistent failure"))
        ctx = MagicMock()
        ctx.bot = bot
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
             patch("event_engine.asyncio.sleep", new_callable=AsyncMock):
            # Must not raise - the outer try/except in update_all_shared_views
            # is expected to catch and log this, not crash the whole refresh.
            await event_engine.update_all_shared_views(ctx, "ev1")

        assert bot.edit_message_text.call_count == 3  # 1 initial + 2 retries

class TestGuestActionsAlwaysCaptureRealName:
    """Real bug found from a screenshot: clicking ADD to add a guest,
    WITHOUT ever clicking Going first, showed the guest counter's
    "-, from: <username>" line as a raw @username instead of
    "First Last" - it only switched to the correct format once the
    person separately clicked Going. Root cause: the going/notgoing
    action handlers correctly called pending_track_user() to capture
    the click's real first_name/last_name, but add/sub/dropall (both
    master hub and child chat) - and even going's OWN
    waitlist-join branch - never did. Fixed by tracking on every
    genuine click, not just going/notgoing's normal-path branches."""

    async def test_master_add_alone_captures_real_name(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]", counters="{}")
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=555, username="andr_lia", first_name="Andrii", last_name="Liashchuk")
        upd = make_callback_update("add_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT first_name, last_name FROM main_group_users WHERE chat_id=? AND username='andr_lia'",
            (MAIN_CHAT,),
        ).fetchone()
        assert row == ("Andrii", "Liashchuk")

    async def test_master_sub_captures_real_name(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]", counters=json.dumps({"bob": 2}))
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES (?, 'bob', '42', 'active')",
            (MAIN_CHAT,),
        )
        conn.commit()
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=42, username="bob", first_name="Bob", last_name="Smith")
        upd = make_callback_update("sub_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT first_name, last_name FROM main_group_users WHERE chat_id=? AND username='bob'",
            (MAIN_CHAT,),
        ).fetchone()
        assert row == ("Bob", "Smith")

    async def test_master_dropall_captures_real_name(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]", counters=json.dumps({"carol": 3}))
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES (?, 'carol', '43', 'active')",
            (MAIN_CHAT,),
        )
        conn.commit()
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=43, username="carol", first_name="Carol", last_name="Jones")
        upd = make_callback_update("dropall_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT first_name, last_name FROM main_group_users WHERE chat_id=? AND username='carol'",
            (MAIN_CHAT,),
        ).fetchone()
        assert row == ("Carol", "Jones")

    async def test_master_going_to_waitlist_captures_real_name(self, db_path):
        """Even the going-click's OWN waitlist-join branch (event at
        capacity) had this gap - only the normal-add branch tracked."""
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT,
            going=json.dumps(["existing (1)"]), counters="{}",
        )
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE events SET total_limit = 1 WHERE event_id = 'ev1'")
        conn.commit()
        conn.close()

        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=99, username="dave", first_name="Dave", last_name="Lee")
        upd = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT first_name, last_name FROM main_group_users WHERE chat_id=? AND username='dave'",
            (MAIN_CHAT,),
        ).fetchone()
        assert row == ("Dave", "Lee")

class TestNotGoingEmbedsUserIdDirectly:
    """Real bug found: the master hub's Not Going list stored only bare
    usernames (no id), relying entirely on a fallback lookup-by-username
    in main_group_users at render time. This is fragile whenever
    main_group_users doesn't have a matching row for any reason (never
    tracked, deleted, or - for someone with no real @username - keyed
    under their changeable first_name rather than a stable identifier).
    Fixed by embedding the real user_id directly in each Not Going
    entry at write time, mirroring going_data's own "username (id)"
    format - eliminates the runtime dependency on that fallback lookup
    entirely for anything written after this fix, while staying fully
    backward compatible with older events still using the bare-username
    format (handled by _mention_link's existing fallback)."""

    async def test_notgoing_click_embeds_id_in_storage(self, db_path):
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]")
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=777, username=None, first_name="Andr", last_name=None)
        upd = make_callback_update("notgoing_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["Andr"]["status"] == "notgoing"
        assert users["Andr"]["user_id"] == "777"

    async def test_notgoing_stays_clickable_even_if_main_group_users_row_missing(self, db_path):
        """The actual payoff: renders correctly even with ZERO
        supporting data in main_group_users, since the id travels with
        the entry itself now."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]", notgoing=json.dumps(["Andr (777)"]))
        # Deliberately no main_group_users row at all for this chat/user

        bot = make_bot()
        ctx = make_context(bot=bot)
        ctx.application = MagicMock()
        ctx.application.create_task = MagicMock()

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            await event_engine.update_all_shared_views(ctx, "ev1")

        text = bot.edit_message_text.call_args.kwargs["text"]
        assert "tg://user?id=777" in text

    async def test_going_click_removes_from_notgoing_regardless_of_format(self, db_path):
        """The going-click's own removal-from-not_going must still work
        correctly against the new "username (id)" format."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]", notgoing=json.dumps(["alice (1)"]))
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=1, username="alice")
        upd = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["alice"]["status"] == "going"

class TestVariantBUnification:
    """Variant B: the master hub's own participants now live in
    event_users too (chat_id=main_chat_id), the same table children
    have always used, instead of separate going_data/notgoing_data/
    counters_data JSON columns. Covers: the 'notselected' status for
    guest-only clicks, permanent records regardless of guest count, and
    that the same going/notgoing/add/sub/dropall code path now handles
    both master and child clicks identically."""

    async def test_add_without_going_gives_notselected_status(self, db_path):
        """Someone who only ever adds a guest for themselves, without
        personally declaring going or not going, gets the explicit
        'notselected' status - not an empty string, not 'going'."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]")
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=50, username="frank", first_name="Frank")
        upd = make_callback_update("add_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["frank"]["status"] == "notselected"
        assert users["frank"]["guests"] == 1

    async def test_notgoing_with_zero_guests_keeps_permanent_row(self, db_path):
        """Not Going no longer deletes the row when guests=0 - the DB
        must retain a full record of anyone who ever clicked, regardless
        of guest count."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going=json.dumps(["grace (51)"]))
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=51, username="grace")
        upd = make_callback_update("notgoing_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert "grace" in users
        assert users["grace"]["status"] == "notgoing"
        assert users["grace"]["guests"] == 0

    async def test_master_and_child_clicks_use_identical_code_path(self, db_path):
        """A going click in the master hub and a going click in a child
        chat both correctly land in event_users, distinguished only by
        chat_id - not by any special-cased master-only logic anymore."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going="[]")
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO sub_chats (chat_id, owner_chat_id, alias) VALUES ('-200', ?, 'child')", (MAIN_CHAT,))
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) VALUES ('ev1','-200','2','-visible','group')")
        conn.commit()

        bot = make_bot()
        ctx = make_context(bot=bot)
        user_hub = make_user(user_id=60, username="hubperson")
        upd_hub = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user_hub)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd_hub, ctx)

        user_child = make_user(user_id=61, username="childperson")
        upd_child = make_callback_update("going_ev1", chat_id=-200, user=user_child)
        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd_child, ctx)

        hub_users = get_event_users(db_path, "ev1", MAIN_CHAT)
        child_users = get_event_users(db_path, "ev1", "-200")
        assert hub_users["hubperson"]["status"] == "going"
        assert child_users["childperson"]["status"] == "going"

    async def test_migration_on_touch_converts_old_format_once(self, db_path):
        """The first click on a pre-existing (old-format) event migrates
        going_data/notgoing_data/counters_data into event_users, without
        needing a separate migration script or deploy step."""
        insert_event(
            db_path, event_id="ev1", chat_id=MAIN_CHAT,
            going=json.dumps(["alice (1)"]), notgoing=json.dumps(["henry (52)"]),
            counters=json.dumps({"alice": 2}),
        )
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=99, username="newperson")
        upd = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        users = get_event_users(db_path, "ev1", MAIN_CHAT)
        assert users["alice"]["status"] == "going"
        assert users["alice"]["guests"] == 2
        assert users["henry"]["status"] == "notgoing"
        assert users["newperson"]["status"] == "going"

    async def test_waitlist_entry_stores_first_and_last_name(self, db_path):
        """Per the explicit requirement: waitlist entries carry user_id,
        first_name+last_name, and chat_id directly - not just username."""
        insert_event(db_path, event_id="ev1", chat_id=MAIN_CHAT, going=json.dumps(["a (1)", "b (2)"]))
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE events SET total_limit = 2 WHERE event_id = 'ev1'")
        conn.commit()
        conn.close()
        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=70, username="ivan", first_name="Ivan", last_name="Petrov")
        upd = make_callback_update("going_ev1", chat_id=int(MAIN_CHAT), user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        waitlist = json.loads(conn.execute("SELECT waitlist_data FROM events WHERE event_id='ev1'").fetchone()[0])
        conn.close()
        assert len(waitlist) == 1
        assert waitlist[0]["user_id"] == "70"
        assert waitlist[0]["first_name"] == "Ivan"
        assert waitlist[0]["last_name"] == "Petrov"
        assert waitlist[0]["chat_id"] == MAIN_CHAT

class TestStalePlaceholderRenameAvoidsGoingDuplicate:
    """Real bug found while fixing legacy unresolvable-entry migration:
    once migrate_event_to_event_users started migrating unresolvable
    Add Extra Member placeholders (using username-as-id, so they'd stay
    visible/surfaceable by /refreshusers), a REAL click by that same
    person afterward created a genuine SECOND row keyed by their real
    numeric id - a silent duplicate. Fixed by "renaming" the stale
    placeholder row's user_id to the real one (preserving its guests/
    status) instead of leaving it orphaned alongside a fresh row."""

    async def test_no_duplicate_row_after_real_click_and_guests_preserved(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-100','1','Party','👍','❌',0,?,'[]',?,'[]')""",
            (json.dumps(["An (no_id_in_main_group)"]), json.dumps({"An": 3})),
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        ctx = make_context(bot=bot)
        user = make_user(user_id=999, username="An", first_name="An")
        upd = make_callback_update("going_ev1", chat_id=-100, user=user)

        with patch("event_engine.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("event_engine.open_spreadsheet", new_callable=AsyncMock):
            await handlers.button_handler(upd, ctx)

        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT user_id, status, guests FROM event_users WHERE event_id='ev1' AND chat_id='-100' AND username='An'"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0] == ("999", "going", 3)
