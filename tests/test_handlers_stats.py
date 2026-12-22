"""
Handler tests: /stats (period parsing, the group report, the Users / Distribution screens, the owner report).
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


class TestParseStatsPeriod:
    """Variant 4 (as requested): flexible "<number><unit>" period
    argument for /stats - d(ays) 1-99999, w(eeks) 1-9999, m(onths)
    1-999, y(ears) 1-99, or "all"/no argument for no filter."""

    @pytest.mark.parametrize("value,expected", [
        (None, "all"),
        ("all", "all"),
        ("30d", "30d"),
        ("1d", "1d"),
        ("99999d", "99999d"),
        ("1w", "1w"),
        ("9999w", "9999w"),
        ("1m", "1m"),
        ("999m", "999m"),
        ("1y", "1y"),
        ("99y", "99y"),
        ("6m", "6m"),
    ])
    def test_valid_periods_including_boundaries(self, value, expected):
        period, error = stats._parse_stats_period(value)
        assert period == expected
        assert error is None

    @pytest.mark.parametrize("value,unit", [
        ("100000d", "d"),
        ("0d", "d"),
        ("10000w", "w"),
        ("0w", "w"),
        ("1000m", "m"),
        ("0m", "m"),
        ("100y", "y"),
        ("0y", "y"),
    ])
    def test_out_of_range_periods_rejected(self, value, unit):
        period, error = stats._parse_stats_period(value)
        assert period is None
        assert error is not None
        assert f"`{unit}`" in error

    @pytest.mark.parametrize("value", ["abc", "30", "30x", "-5d", "5.5d", "d30"])
    def test_invalid_format_rejected(self, value):
        period, error = stats._parse_stats_period(value)
        assert period is None
        assert "Invalid period" in error

    def test_labels_read_naturally_for_singular_amounts(self):
        assert stats._stats_period_label("1y") == "Last Year"
        assert stats._stats_period_label("1m") == "Last Month"
        assert stats._stats_period_label("1w") == "Last Week"
        assert stats._stats_period_label("1d") == "Last Day"
        assert stats._stats_period_label("6m") == "Last 6 months"
        assert stats._stats_period_label("all") == "All Time"

class TestStatsCommand:
    """Item 7: new /stats command, gated on the "stats" PRO feature, shows
    event activity stats for the calling hub: total events ever created,
    how many were closed, and total/average headcount (going + guests)
    across every closed event."""

    async def test_free_hub_rejected(self, db_path):
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        await stats.stats_command(upd, ctx)

        assert "PRO" in msg.reply_text.call_args.args[0]

    async def test_pro_hub_computes_correct_stats(self, db_path):
        insert_premium(db_path, chat_id="-1")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Open Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev2','-1','2','Closed 1','👍','❌',2,?,'[]',?,'[]')""",
            (json.dumps(["a (1)", "b (2)", "c (3)"]), json.dumps({"a": 2})),
        )
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev3','-1','3','Closed 2','👍','❌',2,?,'[]','{}','[]')""",
            (json.dumps(["d (4)"]),),
        )
        conn.commit()

        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Events created: 3" in text
        assert "Events closed: 2" in text
        assert "Attendance, total \\(going \\+ guests\\): 6" in text
        assert "Attendance, average per event: 3\\.0" in text

    async def test_no_closed_events_avoids_division_by_zero(self, db_path):
        insert_premium(db_path, chat_id="-1")
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Open Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.commit()

        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Events created: 1" in text
        assert "Events closed: 0" in text
        assert "Attendance, total \\(going \\+ guests\\): 0" in text
        assert "Attendance, average per event: 0" in text

    async def test_no_events_at_all(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Events created: 0" in text
        assert "Events closed: 0" in text

    async def test_text_argument_period_is_used(self, db_path):
        """Variant 4: /stats <period> as a text argument actually
        drives the filtering, not just the buttons."""
        insert_premium(db_path, chat_id="-1")
        conn = sqlite3.connect(db_path)
        recent = datetime.now().strftime("%d.%m.%Y %H:%M:%S.%f")[:-3]
        old = (datetime.now() - timedelta(days=400)).strftime("%d.%m.%Y %H:%M:%S.%f")[:-3]
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data, created_date) "
            "VALUES ('ev_recent','-1','1','Recent','👍','❌',0,'[]','[]','{}','[]',?)", (recent,)
        )
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data, created_date) "
            "VALUES ('ev_old','-1','2','Old','👍','❌',0,'[]','[]','{}','[]',?)", (old,)
        )
        conn.commit()

        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["30d"])

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Events created: 1" in text, "only the recent event should count under 30d"
        assert "Last 30 days" in text

    async def test_invalid_text_argument_shows_error_not_stats(self, db_path):
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=["100000d"])

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "out of range" in text
        assert "Events created" not in text

    async def test_reply_includes_users_button(self, db_path):
        """Item: /stats no longer has period-selection buttons (period
        is text-argument only now) - just "Users" and "Distribution"
        buttons instead."""
        insert_premium(db_path, chat_id="-1")
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(args=[])

        await stats.stats_command(upd, ctx)

        kb = msg.reply_text.call_args.kwargs.get("reply_markup")
        assert kb is not None
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert labels == ["👥 Users", "📊 Distribution"]

    async def test_period_filtering_excludes_old_events(self, db_path):
        """Item 2: an event created over a year ago must be excluded
        from the "1y"/"6m" views but still counted under "all"."""
        insert_premium(db_path, chat_id="-1")
        conn = sqlite3.connect(db_path)
        recent = datetime.now().strftime("%d.%m.%Y %H:%M:%S.%f")[:-3]
        old = (datetime.now() - timedelta(days=400)).strftime("%d.%m.%Y %H:%M:%S.%f")[:-3]
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data, created_date) "
            "VALUES ('ev_recent','-1','1','Recent','👍','❌',0,'[]','[]','{}','[]',?)", (recent,)
        )
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data, created_date) "
            "VALUES ('ev_old','-1','2','Old','👍','❌',0,'[]','[]','{}','[]',?)", (old,)
        )
        conn.commit()

        all_amount, _, _, _ = stats._compute_stats("-1", "all")
        year_amount, _, _, _ = stats._compute_stats("-1", "1y")
        sixmo_amount, _, _, _ = stats._compute_stats("-1", "6m")

        assert all_amount == 2
        assert year_amount == 1
        assert sixmo_amount == 1

    async def test_event_with_no_created_date_excluded_from_periods_but_counted_in_all(self, db_path):
        """A pre-migration event (created_date IS NULL) can't be
        placed in any specific period, but must still count under
        "all time"."""
        insert_premium(db_path, chat_id="-1")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev_nodate','-1','1','NoDate','👍','❌',0,'[]','[]','{}','[]')"
        )
        conn.commit()

        all_amount, _, _, _ = stats._compute_stats("-1", "all")
        year_amount, _, _, _ = stats._compute_stats("-1", "1y")

        assert all_amount == 1
        assert year_amount == 0

    async def test_users_button_shows_top3_and_back_button(self, db_path):
        """Clicking "Users" switches the SAME message to show the
        top-3 guest-inviter lists, with a Back-to-Stats button."""
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev1','-100','1','Party','👍','❌',2,'[]','[]','{}','[]')"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) "
            "VALUES ('ev1','-100','1','alice','Alice','A','going',5)"
        )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) "
            "VALUES ('ev1','-100','2','bob','Bob','B','going',2)"
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        query = MagicMock()
        query.data = "statsusers_-100:all"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.message.reply_text = AsyncMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        admin = make_user(user_id=1)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = make_chat(chat_id=-100)
        ctx = make_context(bot=bot)

        await stats.stats_users_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "Top Users" in text
        assert "Most events attended" in text
        assert "Alice" in text
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert labels == ["🔙 Back to Stats"]

    async def test_top_users_resolves_name_across_chats_not_just_hub(self, db_path):
        """Real bug fixed (item 1): _compute_top_users aggregates
        across every chat (hub + children), but always passed the
        HUB's own chat_id to the get_display_name fallback lookup -
        if a person's real main_group_users row lives under a CHILD
        chat's chat_id (not the hub's), that chat-scoped lookup failed
        to find them, silently showing their username instead of
        "First Last". Now tracks the actual chat_id they were seen
        under and uses that for the lookup."""
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        # This person's name is ONLY on file under the CHILD chat -
        # never the hub.
        conn.execute(
            "INSERT INTO main_group_users (chat_id, username, user_id, first_name, last_name) "
            "VALUES ('-200','mk10x2','555','Mykola','K')"
        )
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev1','-100','1','Party','👍','❌',2,'[]','[]','{}','[]')"
        )
        # event_users row has NO first_name/last_name captured directly
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) "
            "VALUES ('ev1','-200','555','mk10x2',NULL,NULL,'going',1)"
        )
        conn.commit()

        _, top_by_total, _ = stats._compute_top_users("-100", "all")

        assert "Mykola K" in top_by_total[0][0], f"expected the real name, got: {top_by_total[0][0]}"
        assert "mk10x2" not in top_by_total[0][0], "must not fall back to the bare username"
        assert "tg://user?id=555" in top_by_total[0][0]

    async def test_attendance_ranking_is_distinct_from_guest_rankings(self, db_path):
        """Requested addition: a "Top 3 by attendance" section, ranked
        by raw events attended - distinct from total/average guests.
        Dave attends 3 events with 0 guests each (tops attendance,
        absent from the guest lists); Eve attends 1 event with 20
        guests (tops total/average, but loses attendance to Dave)."""
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        for i in range(3):
            conn.execute(
                f"INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
                f"event_status, going_data, notgoing_data, counters_data, kicked_data) "
                f"VALUES ('ev{i}','-100','{i}','Party{i}','👍','❌',2,'[]','[]','{{}}','[]')"
            )
            conn.execute(
                f"INSERT INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) "
                f"VALUES ('ev{i}','-100','1','dave','Dave','D','going',0)"
            )
        conn.execute(
            "INSERT INTO event_users (event_id, chat_id, user_id, username, first_name, last_name, status, guests) "
            "VALUES ('ev0','-100','2','eve','Eve','E','going',20)"
        )
        conn.commit()

        top_by_attendance, top_by_total, top_by_average = stats._compute_top_users("-100", "all")

        assert "Dave" in top_by_attendance[0][0], "Dave (3 events) must top attendance"
        assert top_by_attendance[0][1] == 3
        assert "Eve" in top_by_total[0][0], "Eve (20 guests) must top the total-guests list"
        assert "Eve" in top_by_average[0][0], "Eve must also top the average-guests list"

    async def test_users_button_rejects_non_admin(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        query = MagicMock()
        query.data = "statsusers_-100:all"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        non_admin = make_user(user_id=99)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = non_admin
        upd.effective_chat = make_chat(chat_id=-100)
        ctx = make_context(bot=bot)

        await stats.stats_users_callback_handler(upd, ctx)

        query.edit_message_text.assert_not_called()

    async def test_users_button_rejects_expired_subscription(self, db_path):
        """Coverage gap found: the hub's PRO subscription could expire
        BETWEEN the initial /stats call and a later button click - all
        3 stats callback handlers must re-check premium status, not
        just admin status."""
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        query = MagicMock()
        query.data = "statsusers_-100:all"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.message.reply_text = AsyncMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        admin = make_user(user_id=1)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = make_chat(chat_id=-100)
        upd.message = None
        ctx = make_context(bot=bot)

        # No insert_premium() call at all - chat_id -100 is free/unregistered.
        await stats.stats_users_callback_handler(upd, ctx)

        query.edit_message_text.assert_not_called()

    async def test_distribution_button_rejects_expired_subscription(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        query = MagicMock()
        query.data = "statsdist_-100:all:0"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.message.reply_text = AsyncMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        admin = make_user(user_id=1)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = make_chat(chat_id=-100)
        upd.message = None
        ctx = make_context(bot=bot)

        await stats.stats_distribution_callback_handler(upd, ctx)

        query.edit_message_text.assert_not_called()

    async def test_back_button_rejects_expired_subscription(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        query = MagicMock()
        query.data = "statsback_-100:all"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.message.reply_text = AsyncMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        admin = make_user(user_id=1)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = make_chat(chat_id=-100)
        upd.message = None
        ctx = make_context(bot=bot)

        await stats.stats_back_callback_handler(upd, ctx)

        query.edit_message_text.assert_not_called()

    async def test_stats_group_name_dm_branch_resolves_chat_name(self, db_path):
        """Coverage gap found: _stats_group_name's is_dm=True branch
        (looking up the hub's chat_name for the header when the button
        was clicked from a DM, not the group itself) was untested."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name) VALUES ('-100', 'My Awesome Group')")
        conn.commit()
        conn.close()

        name = await stats._stats_group_name("-100", is_dm=True)
        assert name == "My Awesome Group"

        name_group_call = await stats._stats_group_name("-100", is_dm=False)
        assert name_group_call is None, "must return None when NOT called from a DM (no header needed)"

    async def test_distribution_hub_row_says_total_events_children_say_events_shared(self, db_path):
        """Item 3 requested wording: the master hub's own row must say
        "Total events" (it's not "shared to" itself, it's the origin),
        while child rows keep "Events shared"."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name) VALUES ('-100','Main Hub')")
        conn.execute("INSERT INTO sub_chats (chat_id, chat_name, owner_chat_id) VALUES ('-201','Child','-100')")
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev0','-100','1','P','👍','❌',2,'[]','[]','{}','[]')"
        )
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                     "VALUES ('ev0','-100','1','hub','going',0)")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                     "VALUES ('ev0','-201','m0','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                     "VALUES ('ev0','-201','2','kid','going',1)")
        conn.commit()

        text, _, _ = stats._build_distribution_text("-100", "all", 0)
        hub_block = text.split("*Main Hub*")[1].split("*Child*")[0]
        child_block = text.split("*Child*")[1]
        assert "Total events:" in hub_block
        assert "Events shared:" not in hub_block
        assert "Events shared:" in child_block
        assert "Total events:" not in child_block

    async def test_distribution_hub_first_then_by_events_shared(self, db_path):
        """Requested: the master hub is always first, other chats
        sorted by events_shared descending."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, subs_date_end) VALUES "
                     "('-100','Main Hub','PRO','2099-01-01 00:00:00')")
        conn.execute("INSERT INTO sub_chats (chat_id, chat_name, owner_chat_id) VALUES ('-201','Popular Child','-100')")
        conn.execute("INSERT INTO sub_chats (chat_id, chat_name, owner_chat_id) VALUES ('-202','Rare Child','-100')")
        for eid in range(3):
            conn.execute(
                f"INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
                f"event_status, going_data, notgoing_data, counters_data, kicked_data) "
                f"VALUES ('ev{eid}','-100','{eid}','P{eid}','👍','❌',2,'[]','[]','{{}}','[]')"
            )
            conn.execute(f"INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                         f"VALUES ('ev{eid}','-100','1','hub','going',0)")
            conn.execute(f"INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                         f"VALUES ('ev{eid}','-201','m{eid}','-visible','group')")
            conn.execute(f"INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                         f"VALUES ('ev{eid}','-201','2','popular','going',1)")
        # Rare Child only shared to 1 of the 3 events
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                     "VALUES ('ev0','-202','m9','-visible','group')")
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                     "VALUES ('ev0','-202','3','rare','going',1)")
        conn.commit()

        rows = stats._compute_distribution("-100", "all")
        assert rows[0]["chat_id"] == "-100", "hub must be first regardless of events_shared"
        assert rows[1]["chat_id"] == "-201", "Popular Child (3 shares) before Rare Child (1 share)"
        assert rows[2]["chat_id"] == "-202"

    async def test_distribution_excludes_chats_with_zero_members(self, db_path):
        """Requested filter: only chats with at least 1 total member
        across their events appear at all."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name) VALUES ('-100','Main Hub')")
        conn.execute("INSERT INTO sub_chats (chat_id, chat_name, owner_chat_id) VALUES ('-201','Empty Child','-100')")
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev0','-100','1','P','👍','❌',2,'[]','[]','{}','[]')"
        )
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                     "VALUES ('ev0','-100','1','hub','going',0)")
        conn.execute("INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                     "VALUES ('ev0','-201','m0','-visible','group')")
        # -201 was shared to, but literally nobody from there attended
        conn.commit()

        rows = stats._compute_distribution("-100", "all")
        chat_ids = {r["chat_id"] for r in rows}
        assert "-201" not in chat_ids, "a chat with zero total members must be excluded entirely"
        assert "-100" in chat_ids

    async def test_distribution_paginates_over_5_chats(self, db_path):
        """Requested: paginate with Prev/Next when more than 5 chats."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name) VALUES ('-100','Main Hub')")
        for i in range(1, 8):  # hub + 7 children = 8 total, needs 2 pages at 5/page
            conn.execute(f"INSERT INTO sub_chats (chat_id, chat_name, owner_chat_id) VALUES ('-{200+i}','C{i}','-100')")
        conn.execute(
            "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, "
            "event_status, going_data, notgoing_data, counters_data, kicked_data) "
            "VALUES ('ev0','-100','1','P','👍','❌',2,'[]','[]','{}','[]')"
        )
        conn.execute("INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                     "VALUES ('ev0','-100','1','hub','going',0)")
        for i in range(1, 8):
            cid = f"-{200+i}"
            conn.execute(f"INSERT INTO event_shares (event_id, chat_id, message_id, share_mode, chat_type) "
                         f"VALUES ('ev0','{cid}','m{i}','-visible','group')")
            conn.execute(f"INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) "
                         f"VALUES ('ev0','{cid}','{100+i}','u{i}','going',1)")
        conn.commit()

        text0, total_pages, page0 = stats._build_distribution_text("-100", "all", 0)
        assert total_pages == 2
        assert page0 == 0
        assert text0.count("Total events:") == 1  # the hub's own row
        assert text0.count("Events shared:") == 4  # the 4 children on this page

        text1, _, page1 = stats._build_distribution_text("-100", "all", 1)
        assert page1 == 1
        assert text1.count("Events shared:") == 3

    async def test_distribution_button_rejects_non_admin(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        query = MagicMock()
        query.data = "statsdist_-100:all:0"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        non_admin = make_user(user_id=99)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = non_admin
        upd.effective_chat = make_chat(chat_id=-100)
        ctx = make_context(bot=bot)

        await stats.stats_distribution_callback_handler(upd, ctx)

        query.edit_message_text.assert_not_called()

    async def test_back_button_returns_to_stats_view(self, db_path):
        insert_premium(db_path, chat_id="-100")
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        query = MagicMock()
        query.data = "statsback_-100:all"
        query.message = MagicMock()
        query.message.chat = MagicMock(type="group")
        query.message.sender_chat = None
        query.message.reply_text = AsyncMock()
        query.answer = AsyncMock()
        query.edit_message_text = AsyncMock()
        admin = make_user(user_id=1)
        upd = MagicMock()
        upd.callback_query = query
        upd.effective_user = admin
        upd.effective_chat = make_chat(chat_id=-100)
        ctx = make_context(bot=bot)

        await stats.stats_back_callback_handler(upd, ctx)

        text = query.edit_message_text.call_args.args[0]
        assert "Event Stats" in text
        kb = query.edit_message_text.call_args.kwargs.get("reply_markup")
        labels = [b.text for row in kb.inline_keyboard for b in row]
        assert labels == ["👥 Users", "📊 Distribution"]

class TestStatsDashCommand:
    """Item 1: /stats -a - owner-only bot-wide report (groups/channels
    the bot is in, with/without admin rights, FREE/PRO split) -
    completely bypasses the normal per-hub resolve/premium flow."""

    OWNER_ID = 555

    async def test_non_owner_gets_silence(self, db_path):
        chat = make_chat(chat_id=-999, chat_type="private")
        non_owner = make_user(user_id=999)
        msg = make_message(chat=chat)
        msg.sender_chat = None
        upd = make_update(chat=chat, user=non_owner, message=msg)
        ctx = make_context(args=["-o"])

        with patch("stats.OWNER_USER_IDS", {self.OWNER_ID}):
            await stats.stats_command(upd, ctx)

        msg.reply_text.assert_not_called()

    async def test_owner_gets_correct_counts(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, role) VALUES ('-1','G1','FREE','MEMBER')")
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, role, subs_date_end) VALUES ('-2','G2','PRO','ADMIN','2099-01-01 00:00:00')")
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, role) VALUES ('-3','G3','FREE','ADMIN')")
        conn.execute("INSERT INTO all_channels (chat_id, chat_name, role) VALUES ('-10','C1','MEMBER')")
        conn.execute("INSERT INTO all_channels (chat_id, chat_name, role) VALUES ('-11','C2','ADMIN')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-999, chat_type="private")
        owner = make_user(user_id=self.OWNER_ID)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner, message=msg)
        ctx = make_context(args=["-o"])

        with patch("stats.OWNER_USER_IDS", {self.OWNER_ID}):
            await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Groups: 3 \\(bot is admin in 2\\)" in text
        assert "Channels: 2 \\(bot is admin in 1\\)" in text
        assert "Groups FREE: 2 · PRO: 1 \\(33% PRO\\)" in text

    async def test_owner_bypasses_normal_hub_flow_entirely(self, db_path):
        """No PRO subscription, no hub resolution - -a must work
        regardless, since it's a bot-wide owner report, not a per-hub
        one."""
        chat = make_chat(chat_id=-999, chat_type="private")
        owner = make_user(user_id=self.OWNER_ID)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner, message=msg)
        ctx = make_context(args=["-o"])

        with patch("stats.OWNER_USER_IDS", {self.OWNER_ID}):
            await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "PRO" not in text or "Groups FREE" in text  # no "PRO-only feature" rejection message
        assert "Bot\\-wide Stats" in text

    async def test_zero_counts_when_nothing_registered(self, db_path):
        chat = make_chat(chat_id=-999, chat_type="private")
        owner = make_user(user_id=self.OWNER_ID)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=owner, message=msg)
        ctx = make_context(args=["-o"])

        with patch("stats.OWNER_USER_IDS", {self.OWNER_ID}):
            await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Groups: 0 \\(bot is admin in 0\\)" in text
        assert "Channels: 0 \\(bot is admin in 0\\)" in text

class TestStatusStatsShowGroupNameWhenCalledFromDM:
    """Real bug found: /status and /stats gave zero indication of WHICH
    group they were reporting on when called from a DM. The actual
    tier-check logic (resolve_hub_chat_id, is_premium) was verified
    correct - the real issue is that a DM's 'sticky selected group' can
    silently differ from whichever group the person is thinking of
    (e.g. they administer multiple groups), with nothing in the reply
    to reveal that. Now prepends 'for <Group Name>' when called via DM;
    unchanged when called directly inside the group (redundant there)."""

    async def test_status_in_group_has_no_group_name_prefix(self, db_path):
        insert_premium(db_path, chat_id="-100")
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await subscription.plan_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert text.startswith("📊 *Plan*")

    async def test_status_via_dm_shows_group_name(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO all_groups (chat_id, chat_name, type, subs_date_end) VALUES ('-100','My Awesome Group','PRO','2099-01-01 00:00:00')"
        )
        conn.commit()

        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()
        ctx.user_data = {"selected_hub_chat_id": "-100"}

        await subscription.plan_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Plan for My Awesome Group" in text

    async def test_stats_via_dm_shows_group_name(self, db_path):
        insert_premium(db_path, chat_id="-100")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE all_groups SET chat_name = 'Stats Test Group' WHERE chat_id = '-100'")
        conn.commit()

        chat = make_chat(chat_id=1, chat_type="private")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context()
        ctx.user_data = {"selected_hub_chat_id": "-100"}

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "Event Stats for Stats Test Group" in text

    async def test_stats_in_group_has_no_group_name_prefix(self, db_path):
        insert_premium(db_path, chat_id="-100")
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context()

        await stats.stats_command(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert text.startswith("📊 *Event Stats*")
