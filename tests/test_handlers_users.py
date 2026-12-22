"""
Handler tests: /adduser, /updateuser, /listusers, /refreshusers and /refreshusers -all.
Split out of test_handlers_async.py in 4.14; shared helpers live in tests/handler_helpers.py.
"""

from tests.handler_helpers import *  # noqa: F401,F403
from tests.handler_helpers import _make_fake_button_query  # noqa: F401


# ── /adduser ─────────────────────────────────────────────────────────────────

class TestAdduser:
    """
    Covers the rewritten /adduser logic:
      - a numeric user_id is only added if getChatMember confirms they're
        CURRENTLY in the chat (status left/kicked is a valid, non-exception
        response from Telegram - must be checked explicitly, not just
        "did the call succeed")
      - a @username can only be resolved via the chat's administrator list
        (the Bot API has no username lookup for getChatMember at all)
    """

    async def test_admin_required(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["123456"])

        await users_cmds.adduser(upd, ctx)

        assert "⛔" in msg.reply_text.call_args.args[0]

    async def test_negative_numeric_id_rejected_with_specific_message(self, db_path):
        """Real bug fixed: a negative "user_id" (e.g. mixed up with a
        group/channel chat_id, which IS negative) used to pass the
        numeric check (.lstrip("-").isdigit()) but then get sent
        AS-IS (still negative) to Telegram's API, which always
        rejects it - producing a confusing generic error instead of
        this specific, actionable one. Telegram user ids are never
        negative, so this is now caught before ever calling Telegram."""
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["-211500626"])

        await users_cmds.adduser(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "never negative" in reply
        assert "211500626" in reply
        # Must never have attempted the Telegram call with the negative id
        assert bot.get_chat_member.call_count == 1  # only the requester's own admin check

    async def test_comma_glued_to_first_identifier_is_stripped(self, db_path):
        """Real bug fixed: "/adduser 555, 556" (comma right after the
        first number, no space) left "555," as the literal identifier
        via Telegram's own whitespace-only argument splitting - failing
        the numeric check entirely (a comma isn't a digit) and silently
        misclassifying it as a username instead of the number it is."""
        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # requester admin check
            MagicMock(status="member", user=make_user(user_id=555, username="bob")),
            MagicMock(status="member", user=make_user(user_id=556, username="carol")),
        ])
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["555,", "556"])

        await users_cmds.adduser(upd, ctx)

        rows = dict(get_users(db_path))
        assert rows.get("bob") == "active"
        assert rows.get("carol") == "active"

    async def test_numeric_id_currently_in_chat_is_added(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),  # requester admin check
            MagicMock(status="member", user=make_user(user_id=555, username="bob")),
        ])
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["555"])

        await users_cmds.adduser(upd, ctx)

        rows = get_users(db_path)
        assert dict(rows)["bob"] == "active"
        assert "✅ Added" in msg.reply_text.call_args.args[0]

    async def test_already_tracked_user_reported_as_already_in_group_not_added(self, db_path):
        """Real gap fixed: re-running /adduser for someone already
        tracked used to silently report "Added" every single time,
        indistinguishable from genuinely adding them for the first
        time - now reports "Already in group" instead."""
        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),
            MagicMock(status="member", user=make_user(user_id=555, username="bob")),
        ])
        chat = make_chat(chat_id=-100123)
        msg1 = make_message(chat=chat)
        upd1 = make_update(chat=chat, message=msg1)
        ctx1 = make_context(bot=bot, args=["555"])
        await users_cmds.adduser(upd1, ctx1)
        assert "✅ Added" in msg1.reply_text.call_args.args[0]

        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),
            MagicMock(status="member", user=make_user(user_id=555, username="bob")),
        ])
        msg2 = make_message(chat=chat)
        upd2 = make_update(chat=chat, message=msg2)
        ctx2 = make_context(bot=bot, args=["555"])
        await users_cmds.adduser(upd2, ctx2)

        reply2 = msg2.reply_text.call_args.args[0]
        assert "Already in group" in reply2
        assert "✅ Added" not in reply2

    async def test_numeric_id_with_left_status_is_rejected(self, db_path):
        """
        Regression test: getChatMember succeeding with status=left/kicked is
        a VALID response (Telegram remembers a former member) - it must NOT
        be silently treated as "currently in the chat".
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(side_effect=[
            MagicMock(status="administrator"),
            MagicMock(status="left", user=make_user(user_id=555, username="ghost")),
        ])
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["555"])

        await users_cmds.adduser(upd, ctx)

        rows = get_users(db_path)
        assert "ghost" not in dict(rows)
        assert "❌ Failed" in msg.reply_text.call_args.args[0]

    async def test_username_resolved_via_chat_administrators(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        admin_user = make_user(user_id=777, username="carol")
        bot.get_chat_administrators = AsyncMock(return_value=[MagicMock(user=admin_user)])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["@carol"])

        await users_cmds.adduser(upd, ctx)

        rows = get_users(db_path)
        assert dict(rows)["carol"] == "active"

    async def test_username_not_in_admin_list_is_rejected(self, db_path):
        """
        A username that isn't a chat admin (and has never interacted with
        the bot before, so has no stored user_id either) can't be resolved
        at all - the Bot API has no username lookup for getChatMember.
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=["@stranger"])

        await users_cmds.adduser(upd, ctx)

        rows = get_users(db_path)
        assert "stranger" not in dict(rows)
        assert "❌ Failed" in msg.reply_text.call_args.args[0]

# ── /updateuser ───────────────────────────────────────────────────────────────

class TestUpdateuser:
    """Verifies new -a/-active/-p/-passive flag syntax."""

    async def _run(self, db_path, args):
        """Helper: insert a known user then run /updateuser with given args."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=args)
        await users_cmds.updateuser(upd, ctx)
        return get_users(db_path)

    async def test_flag_a_sets_active(self, db_path):
        users = await self._run(db_path, ["alice", "-a"])
        assert dict(users)["alice"] == "active"

    async def test_flag_active_sets_active(self, db_path):
        users = await self._run(db_path, ["alice", "-active"])
        assert dict(users)["alice"] == "active"

    async def test_flag_p_sets_passive(self, db_path):
        users = await self._run(db_path, ["alice", "-p"])
        assert dict(users)["alice"] == "passive"

    async def test_flag_passive_sets_passive(self, db_path):
        users = await self._run(db_path, ["alice", "-passive"])
        assert dict(users)["alice"] == "passive"

    async def test_unknown_flag_replies_error(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["alice", "-frozen"])  # old flag, no longer valid

        await users_cmds.updateuser(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "❌" in msg.reply_text.call_args.args[0]

    async def test_missing_args_replies_error(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(args=["alice"])  # no status flag

        await users_cmds.updateuser(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "❌" in msg.reply_text.call_args.args[0]

    async def test_at_prefix_stripped_from_username(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        upd  = make_update(chat=chat)
        ctx  = make_context(args=["@alice", "-p"])

        await users_cmds.updateuser(upd, ctx)

        users = get_users(db_path)
        assert dict(users)["alice"] == "passive"

# ── /listusers ────────────────────────────────────────────────────────────────

class TestListusers:

    async def test_shows_all_users(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob',  '2','passive')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await users_cmds.listusers(upd, ctx)

        msg.reply_text.assert_awaited_once()
        reply = msg.reply_text.call_args.args[0]
        assert "alice" in reply
        assert "bob"   in reply

    async def test_empty_chat_replies_no_users(self, db_path):
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context()

        await users_cmds.listusers(upd, ctx)

        msg.reply_text.assert_awaited_once()

    async def test_header_shows_count_and_sorts_active_first(self, db_path):
        """Requested: count in the header, active users listed before
        passive ones regardless of insertion order."""
        conn = sqlite3.connect(db_path)
        # Deliberately inserted passive-first to prove sorting, not just row order
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','passive1','1','passive')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','active1','2','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=[])

        await users_cmds.listusers(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Tracked Users \\(2\\)" in reply
        assert reply.index("active1") < reply.index("passive1"), "active must come before passive"

    async def test_dash_a_filters_to_active_only(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','2','passive')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-a"])

        await users_cmds.listusers(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Active Users \\(1\\)" in reply
        assert "alice" in reply
        assert "bob" not in reply

    async def test_dash_active_long_form_works_too(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-active"])

        await users_cmds.listusers(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Active Users \\(1\\)" in reply

    async def test_dash_p_filters_to_passive_only(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','1','active')")
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','2','passive')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-p"])

        await users_cmds.listusers(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Passive Users \\(1\\)" in reply
        assert "bob" in reply
        assert "alice" not in reply

    async def test_dash_passive_long_form_works_too(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','2','passive')")
        conn.commit()
        conn.close()

        chat = make_chat(chat_id=-100123)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, message=msg)
        ctx = make_context(args=["-passive"])

        await users_cmds.listusers(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Passive Users \\(1\\)" in reply

# ── /refreshusers ─────────────────────────────────────────────────────────────

class TestRefreshusers:
    """/refreshusers - syncs the main hub's own tracked user list against
    live Telegram membership and the bound Google Sheet (if any). Admin-
    only; verifies presence via get_chat_member for every tracked user."""

    async def test_non_admin_is_rejected(self, db_path):
        bot              = make_bot()
        # Override: user is NOT admin
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        msg.reply_text.assert_awaited_once()
        assert "⛔️" in msg.reply_text.call_args.args[0]

    async def test_removes_user_who_left(self, db_path):
        """
        Regression test: refreshusers must actually DELETE a departed user
        from main_group_users (so they disappear from /listusers), not just mark
        them 'passive'. Marking-passive-only was the previous behavior and
        is exactly why "the list wasn't cleaned" was reported.
        """
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','alice','111','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        # First get_chat_member call → the requesting admin's own status.
        # Second call → alice's membership check, which comes back 'left'.
        bot.get_chat_member = AsyncMock(
            side_effect=[
                MagicMock(status="administrator"),
                MagicMock(status="left"),
            ]
        )

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        users = get_users(db_path)
        assert dict(users) == {}, "alice must be fully removed, not merely marked passive"

    async def test_kicked_user_is_also_removed(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','bob','222','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(
            side_effect=[
                MagicMock(status="administrator"),
                MagicMock(status="kicked"),
            ]
        )
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        assert dict(get_users(db_path)) == {}

    async def test_still_present_user_is_not_removed(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','carol','333','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(
            side_effect=[
                MagicMock(status="administrator"),
                MagicMock(status="member"),  # carol is still in the chat
            ]
        )
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        assert dict(get_users(db_path)).get("carol") == "active"

    async def test_left_status_overridden_by_admin_list_for_anonymous_admins(self, db_path):
        """Item 3 fix: get_chat_member can incorrectly report an
        anonymous admin ("Remain Anonymous") as "left" even though
        they're still a genuine, current administrator - the admin
        list (get_chat_administrators, confirmed reliable for
        anonymous admins) must take priority over a conflicting
        get_chat_member result, not just delete them outright."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','dave','444','active')")
        conn.commit()
        conn.close()

        dave_user = MagicMock()
        dave_user.id = 444

        bot = make_bot()
        bot.get_chat_member = AsyncMock(
            side_effect=[
                MagicMock(status="administrator"),  # requester's own admin check
                MagicMock(status="left"),  # dave - Telegram incorrectly reports departed
            ]
        )
        bot.get_chat_administrators = AsyncMock(return_value=[MagicMock(user=dave_user)])
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        rows = dict(get_users(db_path))
        assert "dave" in rows, "must NOT be removed - the admin list still confirms them as a current admin"

    async def test_adds_missing_chat_administrator_as_active(self, db_path):
        """
        New behavior: any chat administrator who isn't tracked yet gets
        added with status 'active'. This is the only membership Telegram's
        Bot API actually lets a bot enumerate on demand (getChatAdministrators);
        regular non-admin members are picked up passively elsewhere (on join,
        or the first time they interact), not by this command.
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        admin_user = make_user(user_id=555, username="newadmin", first_name="New")
        admin_user.is_bot = False
        admin_member = MagicMock(user=admin_user)
        bot.get_chat_administrators = AsyncMock(return_value=[admin_member])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        users = get_users(db_path)
        assert dict(users).get("newadmin") == "active"
        reply = msg.reply_text.call_args.args[0]
        assert "Added" in reply or "➕" in reply

    async def test_does_not_duplicate_already_tracked_admin(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','existingadmin','555','passive')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        admin_user = make_user(user_id=555, username="existingadmin", first_name="Existing")
        admin_user.is_bot = False
        admin_member = MagicMock(user=admin_user)
        bot.get_chat_administrators = AsyncMock(return_value=[admin_member])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        # Must NOT have been reset back to 'active' just because they're an admin.
        users = get_users(db_path)
        assert dict(users)["existingadmin"] == "passive"

    async def test_empty_chat_still_replies(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot)

        await users_cmds.refreshusers(upd, ctx)

        msg.reply_text.assert_awaited_once()

    async def test_syncs_google_sheets_by_default(self, db_path):
        """
        Regression test for the new default behavior: Google Sheets sync
        used to require the separate -r flag; that flag no longer exists,
        so /refreshusers now always attempts the sync (a no-op on the free
        tier, since sheets are premium-only - see sync_users_sheet).
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        sync_mock = AsyncMock()
        with patch("users.sync_users_sheet", sync_mock):
            await users_cmds.refreshusers(upd, ctx)

        sync_mock.assert_awaited_once()
        reply = msg.reply_text.call_args.args[0]
        assert "Users tab" in reply

    async def test_appends_new_member_to_users_sheet(self, db_path):
        """
        A chat administrator not yet present in the Users tab must get a
        new row: USER_ID, FIRST_NAME, LAST_NAME, USER_NAME, CHAT_ID,
        STATUS="MEMBER", a live DATE_start timestamp, blank DATE_end,
        blank ARCHIVED_USER_NAME.
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        admin_user = make_user(user_id=555, username="newadmin", first_name="New")
        admin_user.is_bot = False
        bot.get_chat_administrators = AsyncMock(return_value=[MagicMock(user=admin_user)])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refreshusers(upd, ctx)

        ws = fake_ss.worksheets["Users"]
        assert len(ws.appended_rows) == 1
        row = ws.appended_rows[0]
        assert row[0] == "555"        # USER_ID
        assert row[1] == "New"        # FIRST_NAME
        assert row[3] == "newadmin"   # USER_NAME
        assert row[4] == "-100123"    # CHAT_ID
        assert row[5] == "MEMBER"     # STATUS
        assert row[6], "DATE_start must be set to a live timestamp"
        assert row[7:9] == ["", ""]   # DATE_end, ARCHIVED_USER_NAME both blank
        reply = msg.reply_text.call_args.args[0]
        assert "Users tab" in reply

    async def test_archives_changed_username(self, db_path):
        """A changed USER_NAME must be archived (comma-joined) and updated, not overwritten silently."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','oldname','111','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        live_member = MagicMock(status="member")
        live_member.user = make_user(user_id=111, username="newname", first_name="New")
        bot.get_chat_member = AsyncMock(
            side_effect=[
                MagicMock(status="administrator"),  # requester admin check
                live_member,                          # user 111 still present, now named "newname"
            ]
        )
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        ws = FakeWorksheet()
        ws.records = [{"USER_ID": "111", "USER_NAME": "oldname", "CHAT_ID": "-100123",
                       "STATUS": "Member", "ARCHIVED_USER_NAME": ""}]
        fake_ss.worksheets["Users"] = ws

        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refreshusers(upd, ctx)

        assert ws.cell_updates["D2"] == [["newname"]]
        assert ws.cell_updates["I2"] == [["oldname"]]

    async def test_appends_further_archived_names_with_comma(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','secondname','111','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        live_member = MagicMock(status="member")
        live_member.user = make_user(user_id=111, username="thirdname", first_name="Third")
        bot.get_chat_member = AsyncMock(
            side_effect=[MagicMock(status="administrator"), live_member]
        )
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        ws = FakeWorksheet()
        ws.records = [{"USER_ID": "111", "USER_NAME": "secondname", "CHAT_ID": "-100123",
                       "STATUS": "Member", "ARCHIVED_USER_NAME": "firstname"}]
        fake_ss.worksheets["Users"] = ws

        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refreshusers(upd, ctx)

        assert ws.cell_updates["I2"] == [["firstname,secondname"]]

    async def test_marks_departed_user_as_left_in_sheet(self, db_path):
        """A Users-sheet row for this CHAT_ID whose person is confirmed gone must get STATUS=Left."""
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-100123','gone','222','active')")
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(
            side_effect=[MagicMock(status="administrator"), MagicMock(status="left")]
        )
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        ws = FakeWorksheet()
        ws.records = [{"USER_ID": "222", "USER_NAME": "gone", "CHAT_ID": "-100123",
                       "STATUS": "Member", "ARCHIVED_USER_NAME": ""}]
        fake_ss.worksheets["Users"] = ws

        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refreshusers(upd, ctx)

        assert ws.cell_updates["F2"] == [["LEFT"]]
        log_rows = fake_ss.worksheets["UserPresenceLog"].appended_rows
        assert len(log_rows) == 1 and log_rows[0][:2] == ["222", "-100123"], "the stay that just ended must be logged"

    async def test_does_not_touch_rows_from_other_places(self, db_path):
        """A Users-sheet row belonging to a DIFFERENT CHAT_ID must never be touched by this chat's refresh."""
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        ws = FakeWorksheet()
        ws.records = [{"USER_ID": "999", "USER_NAME": "elsewhere", "CHAT_ID": "-999999",
                       "STATUS": "Member", "ARCHIVED_USER_NAME": ""}]
        fake_ss.worksheets["Users"] = ws

        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refreshusers(upd, ctx)

        assert ws.cell_updates == {}
        assert ws.appended_rows == []

class TestRefreshusersall:
    """/refreshusersall - the former /refreshusers -g, now its own command."""

    async def test_free_group_is_rejected_with_pro_only_message(self, db_path):
        """
        Regression test: monitored chats can only ever be configured via
        /addmonitor (PRO-only), so this command was already functionally
        inert on FREE - now it says so explicitly instead of a confusing
        'No monitored groups configured' response.
        """
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        await users_cmds.refresh_all_chats(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "PRO" in reply
        assert "No monitored" not in reply

    async def test_no_monitored_children_still_processes_hub_itself(self, db_path):
        """No child chats are monitored, but the hub itself is now always
        processed regardless - refreshusersall covers 'the group the
        command was run in PLUS every monitored child', not just children."""
        insert_premium(db_path, chat_id="-100123")
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="The Hub"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        async def gcm_side_effect(chat_id, user_id):
            return MagicMock(status="administrator")

        bot.get_chat_member = AsyncMock(side_effect=gcm_side_effect)
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        with patch("users.sync_users_sheet", new_callable=AsyncMock):
            await users_cmds.refresh_all_chats(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "The Hub" in reply
        assert "No monitored" not in reply

    async def test_non_admin_is_rejected(self, db_path):
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="member"))
        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        await users_cmds.refresh_all_chats(upd, ctx)

        assert "⛔️" in msg.reply_text.call_args.args[0]

    async def test_left_status_overridden_by_admin_list_for_anonymous_admins(self, db_path):
        """Item 3 fix, monitored-chat path: same as /refreshusers' own
        fix - a "left" result from get_chat_member must not remove
        someone the admin list still confirms as a genuine admin."""
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO sub_chats (chat_id, chat_name, is_monitored, owner_chat_id) VALUES ('-200','Downtown',1,'-100123')"
        )
        conn.execute("INSERT INTO main_group_users (chat_id, username, user_id, status) VALUES ('-200','eve','555','active')")
        conn.commit()
        conn.close()

        eve_user = MagicMock()
        eve_user.id = 555

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="left"))
        bot.get_chat_administrators = AsyncMock(return_value=[MagicMock(user=eve_user, user__is_bot=False)])
        # Ensure the admin's own is_bot attribute reads False, not an
        # auto-generated truthy MagicMock.
        bot.get_chat_administrators.return_value[0].user.is_bot = False

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refresh_all_chats(upd, ctx)

        conn2 = sqlite3.connect(db_path)
        row = conn2.execute("SELECT username FROM main_group_users WHERE chat_id='-200' AND user_id='555'").fetchone()
        assert row is not None, "must NOT be removed - the admin list still confirms them as a current admin"

    async def test_syncs_each_monitored_group(self, db_path):
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO sub_chats (chat_id, chat_name, is_monitored, owner_chat_id) VALUES ('-200','Downtown',1,'-100123')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        fake_ss = FakeSpreadsheet()
        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refresh_all_chats(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Downtown" in reply
        assert "Synced" in reply

    async def test_shows_progress_and_cleans_up_before_final_report(self, db_path):
        """Item 2 (Option B): a progress message is sent immediately,
        edited after each processed chat, then deleted before the
        final detailed report replaces it."""
        insert_premium(db_path, chat_id="-100123")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO sub_chats (chat_id, chat_name, is_monitored, owner_chat_id) VALUES ('-200','Downtown',1,'-100123')"
        )
        conn.commit()
        conn.close()

        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        chat = make_chat(chat_id=-100123)
        msg  = make_message(chat=chat)
        upd  = make_update(chat=chat, message=msg)
        ctx  = make_context(bot=bot, args=[])

        progress_msg = MagicMock()
        progress_msg.edit_text = AsyncMock()
        progress_msg.delete = AsyncMock()
        msg.reply_text = AsyncMock(side_effect=[progress_msg, MagicMock()])

        fake_ss = FakeSpreadsheet()
        with patch("sheets.get_sheet_for_chat", new_callable=AsyncMock), \
             patch("sheets.open_spreadsheet", new_callable=AsyncMock, return_value=fake_ss):
            await users_cmds.refresh_all_chats(upd, ctx)

        assert msg.reply_text.call_count == 2, "expected one progress message + one final report"
        first_call_text = msg.reply_text.call_args_list[0].args[0]
        assert "0/2" in first_call_text  # hub + 1 monitored child = 2 total

        assert progress_msg.edit_text.await_count == 2  # once per chat processed
        last_edit_text = progress_msg.edit_text.call_args_list[-1].args[0]
        assert "2/2" in last_edit_text

        progress_msg.delete.assert_awaited_once()

class TestRefreshusersSurfacesUnresolvedExtraMembers:
    """People added via Verification Mode's Add Extra Member, who could not
    be resolved to a real user_id, live only in the active event's own
    going_data - never in main_group_users (what /refreshusers actually
    syncs to Sheets, which requires a real numeric USER_ID per row).
    Previously silently invisible; now surfaced explicitly in the report."""

    @pytest.fixture(autouse=True)
    def _patch_sheets(self):
        with patch("handlers.get_sheet_for_chat", new_callable=AsyncMock, return_value=None):
            yield

    async def test_unresolved_extra_member_is_surfaced(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Party','👍','❌',0,?,'[]','{}','[]')""",
            (json.dumps(["alice (1)", "ghostuser (no_id_in_main_group)"]),),
        )
        conn.commit()
        bot = make_bot()
        bot.get_chat_administrators = AsyncMock(return_value=[])
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await users_cmds.refreshusers(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "ghostuser" in text
        assert "never resolved" in text

    async def test_no_unresolved_members_no_extra_warning(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Party','👍','❌',0,?,'[]','{}','[]')""",
            (json.dumps(["alice (1)"]),),
        )
        conn.commit()
        bot = make_bot()
        bot.get_chat_administrators = AsyncMock(return_value=[])
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await users_cmds.refreshusers(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "never resolved" not in text

class TestNotifyUsesListusersFormat:
    """/notify now renders pending users the same way /listusers does -
    clickable mentions, not plain @username text."""

    async def test_pending_users_shown_as_mentions(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Party','👍','❌',0,'[]','[]','{}','[]')"""
        )
        conn.execute(
            "INSERT INTO main_group_users (chat_id, user_id, username, first_name, last_name, status) VALUES ('-1','100','alice','Alice','Smith','active')"
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.notify(upd, ctx)

        text = bot.send_message.call_args.kwargs["text"]
        assert "tg://user?id=100" in text
        assert "Alice Smith" in text

    async def test_decided_users_excluded(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute(
            """INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon,
               event_status, going_data, notgoing_data, counters_data, kicked_data)
               VALUES ('ev1','-1','1','Party','👍','❌',0,?,'[]','{}','[]')""",
            (json.dumps(["alice (100)"]),),
        )
        conn.execute(
            "INSERT INTO main_group_users (chat_id, user_id, username, status) VALUES ('-1','100','alice','active')"
        )
        conn.commit()

        bot = make_bot()
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=[])

        await handlers.notify(upd, ctx)

        text = msg.reply_text.call_args.args[0]
        assert "already responded" in text

class TestRefreshusersallCoversHubItself:
    """Design correction: /refreshusersall must cover the group the
    command was run in PLUS every monitored child under it, not just the
    children. The hub's own chat_id is now always included as the first
    entry to process, resolved via a live get_chat() call for its real
    title (works whether called directly or via a DM hub-selection
    override)."""

    async def test_hub_and_monitored_child_both_synced(self, db_path):
        conn = sqlite3.connect(db_path)
        insert_premium(db_path, chat_id="-100")
        conn.execute(
            "INSERT INTO main_group_users (chat_id, user_id, username, first_name, last_name, status) VALUES ('-100','55','hubperson','Hub','Person','active')"
        )
        conn.execute(
            "INSERT INTO sub_chats (chat_id, owner_chat_id, alias, is_monitored, chat_name) VALUES ('-200','-100','child',1,'Monitored Child')"
        )
        conn.execute(
            "INSERT INTO main_group_users (chat_id, user_id, username, first_name, last_name, status) VALUES ('-200','7','childperson','Child','Person','active')"
        )
        conn.commit()

        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Real Hub Name"))
        bot.get_chat_administrators = AsyncMock(return_value=[])

        def _member_mock(username, first_name, last_name):
            m = MagicMock(status="member")
            m.user.username = username
            m.user.first_name = first_name
            m.user.last_name = last_name
            return m

        async def gcm_side_effect(chat_id, user_id):
            if str(user_id) == "1":
                return MagicMock(status="administrator")
            if str(user_id) == "55":
                return _member_mock("hubperson", "Hub", "Person")
            if str(user_id) == "7":
                return _member_mock("childperson", "Child", "Person")
            return MagicMock(status="member")

        bot.get_chat_member = AsyncMock(side_effect=gcm_side_effect)
        chat = make_chat(chat_id=-100, chat_type="supergroup")
        admin_user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=admin_user, message=msg)
        ctx = make_context(bot=bot, args=[])

        sync_calls = []
        async def fake_sync(cid, members, sheet_owner_chat_id=None, left_members=None):
            sync_calls.append((cid, [m[1] for m in members], sheet_owner_chat_id))

        with patch("users.sync_users_sheet", side_effect=fake_sync):
            await users_cmds.refresh_all_chats(upd, ctx)

        reply = msg.reply_text.call_args.args[0]
        assert "Real Hub Name" in reply
        assert "Monitored Child" in reply
        assert any(cid == "-100" and "hubperson" in members for cid, members, _ in sync_calls)
        assert any(cid == "-200" and "childperson" in members for cid, members, _ in sync_calls)
        # The real bug: the monitored child's sheet lookup must use the
        # HUB's own chat_id (-100), not the child's own (-200) - a
        # monitored child is never independently registered in
        # all_groups with its own PRO subscription/sheet_id.
        child_call = next(c for c in sync_calls if c[0] == "-200")
        assert child_call[2] == "-100"

class TestUpdateuserResolvesRealUserIdWhenPossible:
    """Real bug found from user-reported screenshots: /updateuser called
    track_user() without any user_id at all when tracking someone for
    the first time, permanently creating an unlinkable row (no clickable
    mention ever possible in /listusers or Not Going lists) - unlike
    /adduser, which always attempts real resolution first. Now tries the
    same get_chat_administrators-based resolution /adduser already uses,
    with an honest warning when resolution genuinely isn't possible."""

    async def test_admin_username_gets_resolved_to_real_id(self, db_path):
        bot = make_bot()
        admin_match = MagicMock()
        admin_match.user.username = "serhiy"
        admin_match.user.id = 555
        admin_match.user.first_name = "Serhiy"
        admin_match.user.last_name = "Kovalenko"
        bot.get_chat_administrators = AsyncMock(return_value=[admin_match])
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["Serhiy", "-a"])

        await users_cmds.updateuser(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT user_id, first_name, last_name FROM main_group_users WHERE chat_id='-1' AND username='Serhiy'"
        ).fetchone()
        assert row == ("555", "Serhiy", "Kovalenko")

    async def test_unresolvable_username_gives_honest_warning(self, db_path):
        bot = make_bot()
        bot.get_chat_administrators = AsyncMock(return_value=[])
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["Enes", "-a"])

        await users_cmds.updateuser(upd, ctx)

        replies = [c.args[0] for c in msg.reply_text.call_args_list]
        assert any("Could not resolve" in r for r in replies)
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT user_id, status FROM main_group_users WHERE chat_id='-1' AND username='Enes'").fetchone()
        assert row is None, "unresolvable entries should not create any row at all anymore"

    async def test_existing_valid_user_id_is_never_overwritten(self, db_path):
        """A username that ALREADY has a real user_id on file must keep
        it - /updateuser shouldn't re-resolve or touch it."""
        db.track_user("-1", "Serhiy", "active", user_id="999", first_name="Serhiy", last_name="Original")
        bot = make_bot()
        bot.get_chat_administrators = AsyncMock(return_value=[])
        chat = make_chat(chat_id=-1, chat_type="supergroup")
        user = make_user(user_id=1)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=user, message=msg)
        ctx = make_context(bot=bot, args=["Serhiy", "-p"])

        await users_cmds.updateuser(upd, ctx)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT user_id, status, last_name FROM main_group_users WHERE chat_id='-1' AND username='Serhiy'"
        ).fetchone()
        assert row == ("999", "passive", "Original")
        # get_chat_administrators should never even be called - already resolved
        bot.get_chat_administrators.assert_not_called()
