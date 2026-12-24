"""
Join form, 4.16: several named forms per group, and the two kinds of link - ONE-TIME (one person, then an invitation to a chat)
and SHARED (anybody, once each, no invitation; a person who already filled the form in is told so).
"""
import sqlite3
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, ".")
import db
import joinform
from translator import TranslatorError
from tests.test_joinform import (HUB, M1, M2, sql, make_pro, add_child, bot_with, admin_says, opens_link as _opens_link,
                                 picks_language, types, sent_texts)


@pytest.fixture(autouse=True)
def _quiet(db_path):
    joinform._translation_failed_until.clear()
    with patch("translator.translate_texts", new_callable=AsyncMock, side_effect=TranslatorError("off")), \
         patch("joinform.get_sheet_for_chat", new_callable=AsyncMock, return_value=None), \
         patch("joinform._write_sheet_row", new_callable=AsyncMock) as w:
        joinform.set_form_lang(HUB, "en")
        yield w


@pytest.fixture()
def hub(db_path):
    make_pro(db_path)
    add_child(db_path)
    return db_path


async def opens_link(bot, token, user_id=M1, lang="en"):
    """Opens a link; for a SHARED link the person's own session is found and its language chosen."""
    replies = await _opens_link(bot, token, user_id, lang=None)
    mine = sql(db.DB_PATH, "SELECT token, lang FROM join_form_links WHERE kind = 'session' AND parent_token = ? AND user_id = ?", token, str(user_id))
    if mine and not mine[0][1] and lang:
        await picks_language(bot, mine[0][0], lang, user_id)
    elif not mine and lang:
        link = joinform._link(token)
        if link and link["status"] == "filling" and link["user_id"] == str(user_id) and not link["lang"]:
            await picks_language(bot, token, lang, user_id)
    return replies


def token_of(reply):
    return reply.split("start=jf_")[1].split()[0]


class TestMigration:
    def test_an_old_database_gets_a_default_form_holding_everything_it_had(self, tmp_path):
        path = str(tmp_path / "old.db")
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE join_form_questions (id INTEGER PRIMARY KEY AUTOINCREMENT, hub_chat_id TEXT NOT NULL, position INTEGER NOT NULL, "
                     "question TEXT NOT NULL, choices TEXT, translations TEXT)")
        conn.execute("CREATE TABLE join_form_links (token TEXT PRIMARY KEY, hub_chat_id TEXT NOT NULL, target_chat_id TEXT NOT NULL, created_by TEXT, "
                     "created_at TEXT, status TEXT NOT NULL DEFAULT 'new', user_id TEXT, answered_at TEXT, lang TEXT)")
        conn.execute("INSERT INTO join_form_questions (hub_chat_id, position, question) VALUES ('-100', 1, 'Name?')")
        conn.execute("INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, status) VALUES ('t1', '-100', '-200', 'done')")
        conn.commit(); conn.close()
        db.init_db(db_path=path)
        db.init_db(db_path=path)                      # twice: nothing changes
        conn = sqlite3.connect(path)
        forms = conn.execute("SELECT id, hub_chat_id, name FROM join_forms").fetchall()
        assert len(forms) == 1 and forms[0][1:] == ("-100", "default")
        assert conn.execute("SELECT form_id FROM join_form_questions").fetchall() == [(forms[0][0],)]
        assert conn.execute("SELECT form_id, kind FROM join_form_links").fetchall() == [(forms[0][0], "single")]
        conn.close()


class TestSeveralForms:
    async def test_forms_new_list_and_drop(self, hub):
        bot = bot_with()
        assert "created" in (await admin_says(bot, "/joinform new kids"))[0]
        assert "already" in (await admin_says(bot, "/joinform new kids"))[0]
        assert "1-20 letters" in (await admin_says(bot, "/joinform new bad-name!"))[0]
        listing = (await admin_says(bot, "/joinform forms"))[0]
        assert "@default" in listing and "@kids" in listing
        await admin_says(bot, "/joinform @kids lang uk")
        await admin_says(bot, '/joinform @kids add "Скільки років?"')
        assert "dropped" in (await admin_says(bot, "/joinform drop kids"))[0]
        assert [n for _i, n in joinform.list_forms(HUB)] == ["default"]
        assert sql(hub, "SELECT * FROM join_form_questions WHERE question LIKE 'Скільки%'") == []
        assert sql(hub, "SELECT * FROM bot_settings WHERE key = 'joinform.lang:kids'") == []

    async def test_a_group_can_have_five_forms(self, hub):
        bot = bot_with()
        for n in ("a", "b", "c", "d"):
            await admin_says(bot, f"/joinform new {n}")
        assert len(joinform.list_forms(HUB)) == 5
        assert "5 forms" in (await admin_says(bot, "/joinform new e"))[0]

    async def test_questions_and_language_belong_to_one_form_each(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Default question?"')
        await admin_says(bot, "/joinform new kids")
        replies = await admin_says(bot, '/joinform @kids add "Kid question?"')
        assert "First choose the language" in replies[0] and "@kids lang" in replies[0]
        await admin_says(bot, "/joinform @kids lang es")
        await admin_says(bot, '/joinform @kids add "Kid question?"')
        kids = joinform.form_id_by_name(HUB, "kids")
        assert [q["question"] for q in joinform.get_questions(HUB)] == ["Default question?"]
        assert [q["question"] for q in joinform.get_questions(HUB, kids)] == ["Kid question?"]
        assert joinform.form_lang(HUB) == "en" and joinform.form_lang(HUB, kids) == "es"
        assert sql(hub, "SELECT value FROM bot_settings WHERE scope = ? AND key = 'joinform.lang:kids'", HUB) == [("es",)]
        assert "Kid question?" in (await admin_says(bot, "/joinform @kids list"))[0]
        assert "Default question?" in (await admin_says(bot, "/joinform list"))[0]

    async def test_an_unknown_form_name_changes_nothing(self, hub):
        reply = (await admin_says(bot_with(), '/joinform @nothere add "Q"'))[0]
        assert "No form 'nothere'" in reply and joinform.get_questions(HUB) == []

    async def test_without_a_default_form_the_name_is_required(self, hub):
        bot = bot_with()
        await admin_says(bot, "/joinform new a"); await admin_says(bot, "/joinform new b")
        sql(hub, "DELETE FROM join_forms WHERE name = 'default'")
        assert "several forms" in (await admin_says(bot, "/joinform list"))[0]

    async def test_dropping_a_form_stops_its_unused_links_and_keeps_given_answers(self, hub):
        bot = bot_with()
        await admin_says(bot, "/joinform new kids"); await admin_says(bot, "/joinform @kids lang en")
        await admin_says(bot, '/joinform @kids add "Age?"')
        used = token_of((await admin_says(bot, "/joinlink child -form kids"))[0])
        await opens_link(bot, used); await types(bot, "7")
        unused = token_of((await admin_says(bot, "/joinlink child -form kids"))[0])
        await admin_says(bot, "/joinform drop kids")
        assert sql(hub, "SELECT status FROM join_form_links WHERE token = ?", unused) == [("revoked",)]
        assert sql(hub, "SELECT answer FROM join_form_responses WHERE token = ?", used) == [("7",)]


class TestLinksOfAForm:
    async def test_a_link_opens_the_form_it_was_made_for(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Default question?"')
        await admin_says(bot, "/joinform new kids"); await admin_says(bot, "/joinform @kids lang en")
        await admin_says(bot, '/joinform @kids add "Kid question?"')
        token = token_of((await admin_says(bot, "/joinlink child -form kids"))[0])
        assert sql(hub, "SELECT form_id FROM join_form_links WHERE token = ?", token) == [(joinform.form_id_by_name(HUB, "kids"),)]
        await opens_link(bot, token)
        assert "Kid question?" in sent_texts(bot)[-1] and "Default question?" not in sent_texts(bot)[-1]

    async def test_a_link_without_a_form_name_uses_the_default_one(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Default question?"')
        await admin_says(bot, "/joinform new kids")
        token = token_of((await admin_says(bot, "/joinlink child"))[0])
        await opens_link(bot, token)
        assert "Default question?" in sent_texts(bot)[-1]

    async def test_a_link_to_an_empty_or_unknown_form_is_refused(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Q"'); await admin_says(bot, "/joinform new empty")
        assert "no questions" in (await admin_says(bot, "/joinlink child -form empty"))[0]
        assert "No form 'zzz'" in (await admin_says(bot, "/joinlink child -form zzz"))[0]
        assert "needs the name" in (await admin_says(bot, "/joinlink child -form"))[0]
        assert sql(hub, "SELECT * FROM join_form_links") == []

    async def test_the_answers_listing_can_be_cut_to_one_form(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Default question?"')
        await admin_says(bot, "/joinform new kids"); await admin_says(bot, "/joinform @kids lang en")
        await admin_says(bot, '/joinform @kids add "Kid question?"')
        for form_flag, user in (("", M1), ("-form kids", M2)):
            token = token_of((await admin_says(bot, f"/joinlink child {form_flag}"))[0])
            await opens_link(bot, token, user); await types(bot, "answer", user)
        everything = (await admin_says(bot, "/joinform answers"))[0]
        only_kids = (await admin_says(bot, "/joinform @kids answers"))[0]
        assert "Default question?" in everything and "Kid question?" in everything
        assert "Kid question?" in only_kids and "Default question?" not in only_kids


class TestSharedLink:
    async def make(self, bot, extra=""):
        await admin_says(bot, '/joinform add "Your name?"')
        reply = (await admin_says(bot, f"/joinlink -open {extra}"))[0]
        return token_of(reply), reply

    async def test_it_is_made_without_a_target_and_says_so(self, hub):
        bot = bot_with()
        token, reply = await self.make(bot)
        assert "Shared link" in reply and "nobody is invited" in reply.replace("\n", " ").replace("  ", " ") or "no invitation" in reply or "invited anywhere" in reply
        assert sql(hub, "SELECT kind, status, target_chat_id FROM join_form_links WHERE token = ?", token) == [("shared", "open", "")]

    async def test_a_target_or_max_in_the_wrong_place_is_refused(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Q"')
        assert "no target" in (await admin_says(bot, "/joinlink -open child"))[0]
        assert "-max only goes with -open" in (await admin_says(bot, "/joinlink child -max 5"))[0]
        assert "needs a number" in (await admin_says(bot, "/joinlink -open -max lots"))[0]
        assert sql(hub, "SELECT * FROM join_form_links") == []

    async def test_a_person_fills_it_in_and_is_thanked_without_an_invitation(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        await opens_link(bot, token, M1)
        assert "answer a few short questions." in sent_texts(bot)[-2]          # the "no invitation" greeting
        await types(bot, "Ann", M1)
        assert "answers are saved" in sent_texts(bot)[-1] and "t.me/+" not in sent_texts(bot)[-1]
        bot.create_chat_invite_link.assert_not_called()
        session = sql(hub, "SELECT kind, status, user_id, parent_token, target_chat_id FROM join_form_links WHERE kind = 'session'")
        assert session == [("session", "done", str(M1), token, "")]
        assert sql(hub, "SELECT status FROM join_form_links WHERE token = ?", token) == [("open",)]      # the shared link itself stays open
        assert sql(hub, "SELECT answer FROM join_form_responses") == [("Ann",)]

    async def test_many_people_use_the_same_link(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        for user, name in ((M1, "Ann"), (M2, "Bob")):
            await opens_link(bot, token, user); await types(bot, name, user)
        assert sorted(r[0] for r in sql(hub, "SELECT answer FROM join_form_responses")) == ["Ann", "Bob"]
        assert len(sql(hub, "SELECT * FROM join_form_links WHERE kind = 'session'")) == 2

    async def test_somebody_who_has_filled_it_in_is_told_so(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        await opens_link(bot, token, M1); await types(bot, "Ann", M1)
        replies = await opens_link(bot, token, M1)
        assert replies == ["You have already filled in this form. Thank you! ✅"]
        assert len(sql(hub, "SELECT * FROM join_form_links WHERE kind = 'session'")) == 1       # no second session

    async def test_the_check_is_per_form_and_per_person(self, hub):
        bot = bot_with()
        shared, _ = await self.make(bot)
        await admin_says(bot, "/joinform new kids"); await admin_says(bot, "/joinform @kids lang en")
        await admin_says(bot, '/joinform @kids add "Age?"')
        other = token_of((await admin_says(bot, "/joinlink -open -form kids"))[0])
        await opens_link(bot, shared, M1); await types(bot, "Ann", M1)
        replies = await opens_link(bot, other, M1)                    # another form: fine
        assert "already" not in " ".join(replies)
        replies = await opens_link(bot, shared, M2)                   # another person: fine
        assert "already" not in " ".join(replies)

    async def test_the_message_follows_the_telegram_language_of_the_person(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        await opens_link(bot, token, M1); await types(bot, "Ann", M1)
        chat, user = joinform_person(M1)
        user.language_code = "uk"
        upd = joinform_update(chat, user, token)
        await joinform.begin_form(upd, joinform_ctx(bot, token), token)
        assert "вже заповнював" in upd.message.reply_text.call_args.args[0]

    async def test_a_person_in_the_middle_continues_in_the_same_session(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "One?"'); await admin_says(bot, '/joinform add "Two?"')
        token = token_of((await admin_says(bot, "/joinlink -open"))[0])
        await opens_link(bot, token, M1); await types(bot, "first", M1)
        replies = await opens_link(bot, token, M1)
        assert "continue" in replies[0]
        assert len(sql(hub, "SELECT * FROM join_form_links WHERE kind = 'session'")) == 1
        assert "Two?" in sent_texts(bot)[-1]

    async def test_max_stops_it_after_that_many_people(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot, "-max 1")
        await opens_link(bot, token, M1); await types(bot, "Ann", M1)
        replies = await opens_link(bot, token, M2)
        assert "used already" in replies[0]
        assert len(sql(hub, "SELECT * FROM join_form_links WHERE kind = 'session'")) == 1

    async def test_revoking_it_blocks_new_people_but_not_those_already_filling(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "One?"'); await admin_says(bot, '/joinform add "Two?"')
        token = token_of((await admin_says(bot, "/joinlink -open"))[0])
        await opens_link(bot, token, M1)
        await admin_says(bot, f"/joinlink revoke {token}")
        assert "doesn't work" in (await opens_link(bot, token, M2))[0]
        await types(bot, "first", M1)                                  # M1's session goes on
        await types(bot, "second", M1)
        assert "answers are saved" in sent_texts(bot)[-1]

    async def test_a_session_token_is_not_a_link_anybody_can_open(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        await opens_link(bot, token, M1)
        session = sql(hub, "SELECT token FROM join_form_links WHERE kind = 'session'")[0][0]
        assert "doesn't work" in (await opens_link(bot, session, M2))[0]

    async def test_list_shows_the_shared_link_with_its_count_and_hides_sessions(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot, "-max 3")
        await opens_link(bot, token, M1); await types(bot, "Ann", M1)
        listing = (await admin_says(bot, "/joinlink list"))[0]
        assert f"{token}  open" in listing and "1 filled in of 3" in listing and listing.count("\n") == 2

    async def test_the_answers_of_a_shared_link_are_listed_with_the_other_answers(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        await opens_link(bot, token, M1); await types(bot, "Ann", M1)
        assert "Ann" in (await admin_says(bot, "/joinform answers"))[0]

    async def test_without_pro_the_shared_link_is_not_active(self, hub):
        bot = bot_with()
        token, _ = await self.make(bot)
        sql(hub, "UPDATE all_groups SET type = 'FREE' WHERE chat_id = ?", HUB)
        assert "not active" in (await opens_link(bot, token, M1))[0]
        assert sql(hub, "SELECT * FROM join_form_links WHERE kind = 'session'") == []


class TestBothKindsTogether:
    async def test_an_individual_link_still_works_for_somebody_who_filled_the_shared_form(self, hub):
        """The admin chose to invite this person after the open form - the one-time link is not blocked by the earlier pass."""
        bot = bot_with()
        await admin_says(bot, '/joinform add "Name?"')
        shared = token_of((await admin_says(bot, "/joinlink -open"))[0])
        await opens_link(bot, shared, M1); await types(bot, "Ann", M1)
        single = token_of((await admin_says(bot, "/joinlink child"))[0])
        await opens_link(bot, single, M1); await types(bot, "Ann again", M1)
        assert "t.me/+ONETIME" in sent_texts(bot)[-1]

    async def test_stats_count_only_the_links_an_admin_made(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Name?"')
        shared = token_of((await admin_says(bot, "/joinlink -open"))[0])
        for user in (M1, M2):
            await opens_link(bot, shared, user); await types(bot, "x", user)
        made, answered = sql(hub, "SELECT COALESCE(SUM(kind != 'session'), 0), COALESCE(SUM(status IN ('answered', 'done')), 0) FROM join_form_links")[0]
        assert (made, answered) == (1, 2)

    async def test_forgetuser_erases_a_shared_pass_too(self, hub):
        bot = bot_with()
        await admin_says(bot, '/joinform add "Name?"')
        shared = token_of((await admin_says(bot, "/joinlink -open"))[0])
        await opens_link(bot, shared, M1); await types(bot, "Ann", M1)
        sql(hub, "DELETE FROM join_form_responses WHERE token IN (SELECT token FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?)", HUB, str(M1))
        sql(hub, "DELETE FROM join_form_links WHERE hub_chat_id = ? AND user_id = ?", HUB, str(M1))
        await opens_link(bot, shared, M1)                               # the person may fill it in again after being forgotten
        assert sql(hub, "SELECT status FROM join_form_links WHERE kind = 'session' AND user_id = ?", str(M1)) == [("filling",)]


class TestSheetTab:
    async def test_each_form_writes_to_its_own_tab(self, hub, _quiet):
        ws = AsyncMock()
        ws.row_values = AsyncMock(return_value=[])
        ss = AsyncMock()
        ss.worksheet = AsyncMock(side_effect=joinform.WorksheetNotFound("x"))
        ss.add_worksheet = AsyncMock(return_value=ws)
        link = {"hub": HUB, "target": "", "token": "tk", "form_id": joinform.form_id_by_name(HUB, "default") or joinform.create_form(HUB, "default")}
        kids = joinform.create_form(HUB, "kids")
        user = type("U", (), {"id": M1, "username": "u", "first_name": "Ann", "last_name": None})()
        with patch("joinform.get_sheet_for_chat", new_callable=AsyncMock, return_value="sheet"), \
             patch("joinform.open_spreadsheet", new_callable=AsyncMock, return_value=ss):
            await real_write_sheet_row(link, user)
            await real_write_sheet_row({**link, "form_id": kids}, user)
        titles = [c.kwargs["title"] for c in ss.add_worksheet.call_args_list]
        assert titles == ["JoinForm", "JoinForm_kids"]
        assert ws.append_row.call_args.args[0][4] == ""                 # JOINED_TO is empty for a shared pass


# ---- small helpers -------------------------------------------------------------------------------------------------------
from tests.helpers import make_chat, make_context, make_message, make_update, make_user       # noqa: E402

_real = joinform._write_sheet_row            # captured at import: the autouse fixture patches the module attribute per test


def joinform_person(user_id):
    return make_chat(chat_id=user_id, chat_type="private"), make_user(user_id=user_id, username=f"u{user_id}", first_name="Ann")


def joinform_update(chat, user, token):
    return make_update(chat=chat, user=user, message=make_message(chat=chat, user=user, text=f"/start jf_{token}"))


def joinform_ctx(bot, token):
    return make_context(bot=bot, args=[f"jf_{token}"])


async def real_write_sheet_row(link, user):
    await _real(link, user)
