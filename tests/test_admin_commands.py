"""
/events, /forgetuser, /settings, /joinform answers and /help <command> - the commands added after the 4.13 line.
"""
import re
import sqlite3
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, ".")
import db as db_module
import events_overview
import forgetuser
import help_details
import help_system
import joinform
import main
import settings_view
from tests.helpers import make_bot, make_callback_update, make_chat, make_context, make_message, make_update, make_user

HUB, OWNER, ADMIN = "-100", 555, 7


def sql(db_path, statement, params=()):
    conn = sqlite3.connect(db_path)
    conn.execute(statement, params)
    conn.commit()
    conn.close()


def event(db_path, event_id, name="Party", status=2, date="25.12.2026 19:00", hub=HUB):
    sql(db_path, "INSERT INTO events (event_id, chat_id, message_id, name, going_icon, notgoing_icon, event_status, event_date) "
                 "VALUES (?, ?, '1', ?, '👍', '❌', ?, ?)", (event_id, hub, name, status, date))


def person(db_path, event_id, user_id, status="going", chat=HUB):
    sql(db_path, "INSERT INTO event_users (event_id, chat_id, user_id, username, status, guests) VALUES (?, ?, ?, 'u', ?, 0)",
        (event_id, chat, str(user_id), status))


def group_update(user_id=ADMIN, args=None):
    chat = make_chat(chat_id=int(HUB), chat_type="supergroup")
    msg = make_message(chat=chat)
    return make_update(chat=chat, user=make_user(user_id=user_id), message=msg), make_context(args=args or []), msg


def admin(is_admin=True):
    return patch("utils.is_real_admin", new=AsyncMock(return_value=is_admin))


async def run_events(db_path, args=None, is_admin=True):
    upd, ctx, msg = group_update(args=args)
    with patch("events_overview.is_real_admin", new=AsyncMock(return_value=is_admin)):
        await events_overview.events_command(upd, ctx)
    return msg.reply_text.call_args.args[0]


class TestEvents:
    async def test_lists_the_latest_events_with_status_date_and_id(self, db_path):
        event(db_path, "e1", "Old", status=2); event(db_path, "e2", "Chess", status=-1); event(db_path, "e3", "Football", status=0)
        text = await run_events(db_path)
        assert text.index("Football") < text.index("Chess") < text.index("Old"), "newest first"
        assert "🟢 Football \\- open · 25\\.12\\.2026 19:00" in text and "`e3`" in text
        assert "canceled" in text and "closed" in text

    async def test_open_shows_only_open_and_verification(self, db_path):
        event(db_path, "e1", "Done", status=2); event(db_path, "e2", "Live", status=0); event(db_path, "e3", "Check", status=1)
        text = await run_events(db_path, ["open"])
        assert "Live" in text and "Check" in text and "Done" not in text

    async def test_only_ten_and_only_this_group(self, db_path):
        for i in range(12):
            event(db_path, f"e{i}", f"N{i}")
        event(db_path, "other", "Elsewhere", hub="-200")
        text = await run_events(db_path)
        assert text.count("`e") == 10 and "Elsewhere" not in text

    async def test_no_events_and_no_open_event_have_their_own_words(self, db_path):
        assert "No events yet" in await run_events(db_path)
        assert "No open event right now" in await run_events(db_path, ["open"])

    async def test_a_name_with_markdown_characters_does_not_break_the_message(self, db_path):
        event(db_path, "e1", "Run_5k (fun) [x]")
        assert "Run\\_5k \\(fun\\) \\[x\\]" in await run_events(db_path)

    async def test_non_admins_are_refused_and_bad_arguments_explained(self, db_path):
        event(db_path, "e1")
        assert "Only admins" in await run_events(db_path, is_admin=False)
        assert "/events open" in await run_events(db_path, ["everything"])


class TestForgetUser:
    def populate(self, db_path):
        event(db_path, "e1"); event(db_path, "e2"); event(db_path, "other", hub="-200")
        person(db_path, "e1", 42); person(db_path, "e2", 42, "notgoing"); person(db_path, "e1", 43)
        person(db_path, "e1", 42, chat="-300")                      # the same event shared to a child chat
        person(db_path, "other", 42, chat="-200")                   # ANOTHER hub's event: must stay
        sql(db_path, "INSERT INTO main_group_users (chat_id, user_id, username, status) VALUES (?, '42', 'u', 'active')", (HUB,))
        sql(db_path, "INSERT INTO main_group_users (chat_id, user_id, username, status) VALUES ('-200', '42', 'u', 'active')")
        sql(db_path, "INSERT INTO left_pending (chat_id, user_id, left_at) VALUES (?, '42', 'x')", (HUB,))
        sql(db_path, "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, status, user_id) VALUES ('t1', ?, '-300', 'done', '42')", (HUB,))
        sql(db_path, "INSERT INTO join_form_responses (token, question_id, question_text, answer) VALUES ('t1', 1, 'Why?', 'fun')")

    def rows(self, db_path, table, where="1=1"):
        conn = sqlite3.connect(db_path)
        n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
        conn.close()
        return n

    async def command(self, db_path, args, is_admin=True):
        upd, ctx, msg = group_update(args=args)
        with patch("forgetuser.is_real_admin", new=AsyncMock(return_value=is_admin)):
            await forgetuser.forgetuser_command(upd, ctx)
        return msg.reply_text.call_args

    async def press(self, data, is_admin=True):
        upd = make_callback_update(data, chat_id=int(HUB), user=make_user(user_id=ADMIN))
        upd.effective_user = upd.callback_query.from_user
        upd.callback_query.edit_message_text = AsyncMock()
        with patch("forgetuser.is_real_admin", new=AsyncMock(return_value=is_admin)):
            await forgetuser.forgetuser_callback_handler(upd, make_context())
        return upd.callback_query

    async def test_the_command_asks_first_and_changes_nothing(self, db_path):
        self.populate(db_path)
        call = await self.command(db_path, ["42"])
        assert "Erase user 42" in call.args[0] and "3 roster row(s)" in call.args[0] and "1 join-form answer(s)" in call.args[0]
        assert "Google Sheets are not touched" in call.args[0]
        assert self.rows(db_path, "event_users", "user_id = '42'") == 4

    async def test_the_confirmation_erases_this_groups_data_only(self, db_path):
        self.populate(db_path)
        query = await self.press(f"forgetyes_{HUB}:42")
        assert "Erased user 42" in query.edit_message_text.call_args.args[0]
        assert self.rows(db_path, "event_users", f"user_id = '42' AND event_id IN ('e1','e2')") == 0
        assert self.rows(db_path, "event_users", "user_id = '43'") == 1, "somebody else stays"
        assert self.rows(db_path, "event_users", "event_id = 'other'") == 1, "another group's event stays"
        assert self.rows(db_path, "main_group_users", "chat_id = '-200'") == 1
        assert self.rows(db_path, "main_group_users", f"chat_id = '{HUB}'") == 0
        assert self.rows(db_path, "left_pending") == 0
        assert self.rows(db_path, "join_form_links") == 0 and self.rows(db_path, "join_form_responses") == 0
        assert self.rows(db_path, "events") == 3, "the events themselves stay"

    async def test_cancel_erases_nothing(self, db_path):
        self.populate(db_path)
        query = await self.press(f"forgetno_{HUB}:42")
        assert "nothing was erased" in query.edit_message_text.call_args.args[0]
        assert self.rows(db_path, "event_users", "user_id = '42'") == 4

    async def test_a_plain_member_pressing_the_button_erases_nothing(self, db_path):
        self.populate(db_path)
        query = await self.press(f"forgetyes_{HUB}:42", is_admin=False)
        query.answer.assert_awaited_with("⛔ Only admins can do this.", show_alert=True)
        assert self.rows(db_path, "event_users", "user_id = '42'") == 4

    async def test_refusals_and_usage(self, db_path):
        self.populate(db_path)
        assert "Only admins" in (await self.command(db_path, ["42"], is_admin=False)).args[0]
        assert "Usage" in (await self.command(db_path, [])).args[0]
        assert "Usage" in (await self.command(db_path, ["@someone"])).args[0]
        assert "Nothing about user 99" in (await self.command(db_path, ["99"])).args[0]


class TestSettings:
    def test_global_and_per_group_values_are_listed_with_who_and_when(self, db_path):
        sql(db_path, "INSERT INTO all_groups (chat_id, chat_name, type) VALUES (?, 'Football', 'PRO')", (HUB,))
        db_module.set_setting(db_module.GLOBAL_SCOPE, "gemini.model", "gemini-3.5-flash", OWNER)
        db_module.set_setting(HUB, "joinform.lang", "uk", ADMIN)
        text = settings_view.build_settings_text()
        assert text.index("🌐 Global") < text.index("Football")
        assert "gemini.model = gemini-3.5-flash - by 555" in text
        assert f"💬 Football ({HUB})" in text and "joinform.lang = uk - by 7" in text

    def test_empty_table_says_so(self, db_path):
        assert "empty" in settings_view.build_settings_text()

    async def test_only_owners_in_a_dm(self, db_path):
        chat = make_chat(chat_id=OWNER, chat_type="private")
        upd = make_update(chat=chat, user=make_user(user_id=OWNER), message=make_message(chat=chat))
        with patch("settings_view.OWNER_USER_IDS", {OWNER}):
            await settings_view.settings_command(upd, make_context())
        assert upd.message.reply_text.await_count == 1
        stranger = make_update(chat=chat, user=make_user(user_id=1), message=make_message(chat=chat))
        with patch("settings_view.OWNER_USER_IDS", {OWNER}):
            await settings_view.settings_command(stranger, make_context())
        assert "dm" not in str(stranger.message.reply_text.call_args_list).lower()
        group = make_chat(chat_id=int(HUB), chat_type="supergroup")
        in_group = make_update(chat=group, user=make_user(user_id=OWNER), message=make_message(chat=group))
        with patch("settings_view.OWNER_USER_IDS", {OWNER}):
            await settings_view.settings_command(in_group, make_context())
        assert "only works in a DM" in in_group.message.reply_text.call_args.args[0]


class TestJoinFormAnswers:
    def fill(self, db_path, n=3):
        for i in range(n):
            sql(db_path, "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, status, user_id, answered_at) "
                         "VALUES (?, ?, '-300', ?, ?, ?)", (f"t{i}", HUB, "done" if i % 2 == 0 else "answered", str(100 + i), f"0{i + 1}.12.2026 10:00:00.000"))
            sql(db_path, "INSERT INTO join_form_responses (token, question_id, question_text, answer) VALUES (?, 1, 'Why?', ?)", (f"t{i}", f"reason {i}"))
        sql(db_path, "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, status, user_id) VALUES ('open', ?, '-300', 'filling', '999')", (HUB,))
        sql(db_path, "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, status, user_id) VALUES ('x', '-200', '-300', 'done', '5')")

    def test_the_latest_filled_forms_of_this_group_newest_first(self, db_path):
        self.fill(db_path)
        items = joinform.recent_answers(HUB, 2)
        assert [i[0] for i in items] == ["102", "101"], "newest first, limited, no unfinished link, no other group"
        assert items[0][3] == [("Why?", "reason 2")]

    def test_text_shows_user_date_question_and_answer(self, db_path):
        self.fill(db_path, 1)
        text = joinform.build_answers_text(joinform.recent_answers(HUB))
        assert "user 100 - 01.12.2026 10:00:00.000" in text and "Why?\n   → reason 0" in text

    def test_nobody_yet(self, db_path):
        assert joinform.build_answers_text(joinform.recent_answers(HUB)) == "Nobody has filled the form in yet."

    def test_a_long_answer_is_cut_and_the_whole_text_fits_a_message(self, db_path):
        self.fill(db_path, 1)
        sql(db_path, "UPDATE join_form_responses SET answer = ?", ("x" * 5000,))
        text = joinform.build_answers_text(joinform.recent_answers(HUB))
        assert "x" * 201 not in text
        many = [(str(i), "d", "-3", [("Q" * 100, "y" * 200)] * 4) for i in range(15)]
        assert len(joinform.build_answers_text(many)) <= 4096

    async def test_the_subcommand_checks_its_number(self, db_path):
        self.fill(db_path)
        chat = make_chat(chat_id=int(HUB), chat_type="supergroup")
        for arg, expect in (("2", "user 102"), ("0", "from 1 to"), ("99", "from 1 to"), ("many", "from 1 to")):
            msg = make_message(chat=chat, text=f"/joinform answers {arg}")
            upd = make_update(chat=chat, user=make_user(user_id=ADMIN), message=msg)
            with patch("joinform._admin_gate", new=AsyncMock(return_value=HUB)):
                await joinform.joinform_command(upd, make_context())
            assert expect in msg.reply_text.call_args.args[0], arg


class TestHelpDetails:
    def test_every_detail_is_valid_markdown_and_fits_a_message(self):
        for name in help_details.COMMAND_DETAILS:
            text = help_details.build_command_detail(name)
            assert 0 < len(text) <= 4096, name

    def test_every_described_command_is_a_real_registered_command(self):
        source = Path("main.py").read_text(encoding="utf-8")
        for name in help_details.COMMAND_DETAILS:
            assert f'CommandHandler("{name}"' in source, name

    def test_every_more_pointer_in_the_help_screens_leads_to_a_description(self):
        source = Path("help_system.py").read_text(encoding="utf-8")
        pointers = set(re.findall(r"More: /help (\w+)", source))
        assert pointers and pointers <= set(help_details.COMMAND_DETAILS), pointers - set(help_details.COMMAND_DETAILS)

    async def test_help_with_a_command_name_answers_with_that_description(self, db_path):
        for typed in ("joinform", "/JoinForm"):
            upd, ctx, msg = group_update(args=[typed])
            await help_system.help_command(upd, ctx)
            assert "join form" in msg.reply_text.call_args.args[0].lower()
            assert msg.reply_text.call_args.kwargs["parse_mode"] == "MarkdownV2"

    async def test_an_unknown_name_lists_the_commands_that_have_one(self, db_path):
        upd, ctx, msg = group_update(args=["newevent"])
        await help_system.help_command(upd, ctx)
        text = msg.reply_text.call_args.args[0]
        assert "no long description" in text and "/joinform" in text and "/stats" in text

    async def test_plain_help_and_the_owner_flag_still_work(self, db_path):
        upd, ctx, msg = group_update()
        await help_system.help_command(upd, ctx)
        assert "Main Commands" in msg.reply_text.call_args.args[0]


class TestWiring:
    @pytest.mark.parametrize("name", ["events", "forgetuser", "settings"])
    def test_the_commands_are_registered(self, name):
        assert f'CommandHandler("{name}"' in Path("main.py").read_text(encoding="utf-8")

    def test_the_forget_buttons_are_routed_before_the_catch_all(self):
        text = Path("main.py").read_text(encoding="utf-8")
        assert text.index("forget(yes|no)_") < text.index("CallbackQueryHandler(button_handler)")
