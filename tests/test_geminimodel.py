"""/geminimodel: owners see the models available now and choose one (or keep the current). Owner-only, DM-only, and a model is only
saved after it answered a test request."""
import sys
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, ".")
import geminimodel
import translator
from translator import TranslatorError
from tests.helpers import make_bot, make_callback_update, make_chat, make_context, make_message, make_update, make_user

OWNER = 555
MODELS = [{"id": "gemini-3.5-flash"}, {"id": "gemini-3.5-flash-lite"}]


@pytest.fixture(autouse=True)
def _env(monkeypatch, db_path):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    with patch("geminimodel.OWNER_USER_IDS", {OWNER}):
        yield


@pytest.fixture()
def api():
    with patch("translator.list_models", new_callable=AsyncMock, return_value=MODELS) as lm, \
         patch("translator.check_model", new_callable=AsyncMock) as cm:
        yield lm, cm


async def run(args=(), chat_type="private", user_id=OWNER):
    chat = make_chat(chat_id=999 if chat_type == "private" else -999, chat_type=chat_type)
    msg = make_message(chat=chat)
    upd = make_update(chat=chat, user=make_user(user_id=user_id), message=msg)
    await geminimodel.geminimodel_command(upd, make_context(bot=make_bot(), args=list(args)))
    return msg


def buttons(msg):
    markup = msg.reply_text.call_args.kwargs["reply_markup"]
    return [(b.text, b.callback_data) for row in markup.inline_keyboard for b in row]


class TestList:
    async def test_shows_the_current_model_and_the_available_ones_as_buttons_plus_keep(self, api):
        msg = await run()
        text = msg.reply_text.call_args.args[0]
        assert translator.DEFAULT_MODEL in text and "built-in default" in text
        assert buttons(msg) == [("gemini-3.5-flash", "gm_set_gemini-3.5-flash"), ("✅ gemini-3.5-flash-lite", "gm_set_gemini-3.5-flash-lite"),
                                (f"Keep {translator.DEFAULT_MODEL}", "gm_keep")]

    async def test_the_current_model_is_ticked_and_says_who_chose_it(self, api):
        translator.set_model("gemini-3.5-flash", OWNER)
        msg = await run()
        assert ("✅ gemini-3.5-flash", "gm_set_gemini-3.5-flash") in buttons(msg)
        assert f"chosen by {OWNER}" in msg.reply_text.call_args.args[0]

    async def test_a_current_model_that_is_gone_from_the_list_is_flagged(self, api):
        translator.set_model("gemini-retired", OWNER)
        assert "not in the list any more" in (await run()).reply_text.call_args.args[0]

    async def test_without_a_key_it_says_so_and_does_not_call_the_api(self, api, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "")
        msg = await run()
        assert "NOT set" in msg.reply_text.call_args.args[0]
        api[0].assert_not_awaited()

    async def test_a_failing_list_call_keeps_the_current_model(self, api):
        api[0].side_effect = TranslatorError("Gemini answered 500")
        assert "could not get the list" in (await run()).reply_text.call_args.args[0]
        assert translator.get_model() == translator.DEFAULT_MODEL


class TestSwitching:
    async def test_a_model_by_name_is_tested_then_saved(self, api):
        msg = await run(["gemini-3.5-flash"])
        api[1].assert_awaited_once_with("gemini-3.5-flash")
        assert translator.get_model() == "gemini-3.5-flash" and translator.get_model_info()["set_by"] == str(OWNER)
        assert "now translates with gemini-3.5-flash" in msg.reply_text.call_args.args[0]

    async def test_a_model_that_does_not_answer_is_not_saved(self, api):
        api[1].side_effect = TranslatorError("Gemini answered 404: not found")
        msg = await run(["gemini-typo"])
        assert translator.get_model() == translator.DEFAULT_MODEL
        assert "did not work" in msg.reply_text.call_args.args[0] and f"Kept {translator.DEFAULT_MODEL}" in msg.reply_text.call_args.args[0]

    @pytest.mark.parametrize("preview", ["gemini-3.5-flash-preview", "gemini-4-pro-exp", "gemini-3.1-pro-preview-customtools"])
    async def test_preview_and_experimental_builds_are_refused_even_when_typed(self, api, preview):
        msg = await run([preview])
        api[1].assert_not_awaited()
        assert "preview / experimental" in msg.reply_text.call_args.args[0]
        assert translator.get_model() == translator.DEFAULT_MODEL

    @pytest.mark.parametrize("bad", ["../etc", "a b", "x", "gemini/../../x", "m?key=1"])
    async def test_a_name_that_is_not_a_model_id_is_refused_before_any_request(self, api, bad):
        await run([bad])
        api[1].assert_not_awaited()
        assert translator.get_model() == translator.DEFAULT_MODEL

    async def test_choosing_the_current_model_changes_nothing(self, api):
        msg = await run([translator.DEFAULT_MODEL])
        api[1].assert_not_awaited()
        assert "Already using" in msg.reply_text.call_args.args[0]


class TestWhoMayUseIt:
    async def test_a_non_owner_gets_total_silence(self, api):
        msg = await run(user_id=1)
        msg.reply_text.assert_not_called()

    async def test_in_a_group_an_owner_is_told_it_is_dm_only(self, api):
        msg = await run(chat_type="supergroup")
        assert "only works in a DM" in msg.reply_text.call_args.args[0]
        api[0].assert_not_awaited()


class TestButtons:
    def _tap(self, data, user_id=OWNER, chat_type="private"):
        upd = make_callback_update(data, chat_id=999, user=make_user(user_id=user_id))
        upd.callback_query.message.chat.type = chat_type
        upd.callback_query.edit_message_text = AsyncMock()
        return upd

    async def test_tapping_a_model_switches_to_it(self, api):
        upd = self._tap("gm_set_gemini-3.5-flash")
        await geminimodel.geminimodel_callback(upd, make_context(bot=make_bot()))
        assert translator.get_model() == "gemini-3.5-flash"
        assert "now translates with gemini-3.5-flash" in upd.callback_query.edit_message_text.call_args.args[0]

    async def test_keep_leaves_the_model_alone(self, api):
        translator.set_model("gemini-3.5-flash", OWNER)
        upd = self._tap("gm_keep")
        await geminimodel.geminimodel_callback(upd, make_context(bot=make_bot()))
        assert translator.get_model() == "gemini-3.5-flash"
        assert upd.callback_query.edit_message_text.call_args.args[0].startswith("Kept gemini-3.5-flash")

    async def test_a_tap_by_a_non_owner_or_outside_a_dm_does_nothing(self, api):
        for kwargs in ({"user_id": 1}, {"chat_type": "supergroup"}):
            upd = self._tap("gm_set_gemini-3.5-flash", **kwargs)
            await geminimodel.geminimodel_callback(upd, make_context(bot=make_bot()))
            upd.callback_query.edit_message_text.assert_not_called()
        assert translator.get_model() == translator.DEFAULT_MODEL
