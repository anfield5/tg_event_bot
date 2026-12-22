"""
The error and edge paths of the owner commands that change tiers and subscriptions (/setsub, /updatefeature): what the
owner is told when the input is wrong, and that a wrong input changes nothing.
"""
import sqlite3
import sys
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, ".")
import subscription
import owner
from tests.helpers import make_bot, make_chat, make_context, make_message, make_update, make_user

OWNER = 555


def run_args(args, chat_type="private", user_id=OWNER, bot=None):
    chat = make_chat(chat_type=chat_type)
    msg = make_message(chat=chat)
    return make_update(chat=chat, user=make_user(user_id=user_id), message=msg), make_context(bot=bot, args=args), msg


def rows(db_path, query, params=()):
    conn = sqlite3.connect(db_path)
    out = conn.execute(query, params).fetchall()
    conn.close()
    return out


class TestSetsubWrongInput:
    async def call(self, args, bot=None, chat_type="private"):
        upd, ctx, msg = run_args(args, chat_type=chat_type, bot=bot)
        with patch("subscription.OWNER_USER_IDS", {OWNER}), patch("subscription._push_control_sheet_main", new=AsyncMock()):
            await owner.setsub(upd, ctx)
        return msg

    async def test_too_few_arguments_show_the_syntax(self, db_path):
        msg = await self.call(["-100"])
        assert "Syntax" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT * FROM all_groups") == []

    async def test_an_unknown_mode_shows_the_syntax_and_writes_nothing(self, db_path):
        msg = await self.call(["-100", "maybe"])
        assert "Syntax" in msg.reply_text.call_args.args[0] and rows(db_path, "SELECT * FROM all_groups WHERE chat_id = '-100'") == []

    async def test_on_without_a_number_of_days_is_refused(self, db_path):
        for args in (["-100", "on"], ["-100", "on", "many"], ["-100", "on", "-5"]):
            msg = await self.call(args)
            assert "Syntax" in msg.reply_text.call_args.args[0], args
        assert rows(db_path, "SELECT * FROM all_groups") == []

    async def test_a_channel_cannot_get_a_subscription(self, db_path):
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="News", username=None, type="channel"))
        msg = await self.call(["-100", "on", "30"], bot=bot)
        assert "is a channel" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT * FROM all_groups") == []

    async def test_off_for_a_group_the_bot_never_saw_creates_a_free_row(self, db_path):
        msg = await self.call(["-777", "off"])
        assert "turned *off*" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT chat_id, type FROM all_groups") == [("-777", "FREE")]

    async def test_off_downgrades_an_active_pro_group(self, db_path):
        await self.call(["-777", "on", "30"])
        assert rows(db_path, "SELECT type FROM all_groups")[0][0] == "PRO"
        await self.call(["-777", "off"])
        assert rows(db_path, "SELECT type FROM all_groups")[0][0] == "FREE"

    async def test_in_a_group_it_explains_that_it_is_dm_only_and_changes_nothing(self, db_path):
        msg = await self.call(["-100", "on", "30"], chat_type="supergroup")
        assert "only works in a DM" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT * FROM all_groups") == []


class TestUpdatefeatureWrongInput:
    async def call(self, args, chat_type="private", user_id=OWNER):
        upd, ctx, msg = run_args(args, chat_type=chat_type, user_id=user_id)
        with patch("subscription.OWNER_USER_IDS", {OWNER}), patch("owner._push_control_sheet_botconfig", new=AsyncMock()):
            await owner.updatefeature(upd, ctx)
        return msg

    def tier(self, db_path, key="stats"):
        return rows(db_path, "SELECT min_tier, limit_count FROM all_features WHERE feature_key = ?", (key,))[0]

    async def test_no_arguments_show_the_syntax(self, db_path):
        assert "Syntax" in (await self.call([])).reply_text.call_args.args[0]

    async def test_an_unknown_feature_changes_nothing(self, db_path):
        before = rows(db_path, "SELECT feature_key, min_tier, limit_count FROM all_features ORDER BY 1")
        msg = await self.call(["nosuchthing", "-minlevel", "pro"])
        assert "Unknown feature" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT feature_key, min_tier, limit_count FROM all_features ORDER BY 1") == before

    async def test_minlevel_needs_a_real_level(self, db_path):
        before = self.tier(db_path)
        for args in (["stats", "-minlevel"], ["stats", "-minlevel", "gold"]):
            assert "must be followed by one of" in (await self.call(args)).reply_text.call_args.args[0]
        assert self.tier(db_path) == before

    async def test_limit_needs_a_number(self, db_path):
        before = self.tier(db_path)
        for args in (["stats", "-limit"], ["stats", "-limit", "lots"]):
            assert "must be followed by a number" in (await self.call(args)).reply_text.call_args.args[0]
        assert self.tier(db_path) == before

    async def test_a_feature_alone_with_no_flag_is_refused(self, db_path):
        before = self.tier(db_path)
        assert "no changes given" in (await self.call(["stats"])).reply_text.call_args.args[0].lower()
        assert self.tier(db_path) == before

    async def test_a_valid_change_is_applied_and_a_stranger_cannot_make_it(self, db_path):
        stranger_before = self.tier(db_path)
        await self.call(["stats", "-minlevel", "owner", "-limit", "9"], user_id=999)
        assert self.tier(db_path) == stranger_before
        await self.call(["stats", "-minlevel", "free", "-limit", "5"])
        assert self.tier(db_path) == ("FREE", 5)
