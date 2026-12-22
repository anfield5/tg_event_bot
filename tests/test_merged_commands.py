"""
/alias, /monitor, /allchats and /plan: the commands that replaced /setalias /removealias /listaliases,
/addmonitor /removemonitor /listmonitors, /allgroups /allchannels and /status. The old names must be gone from
the bot, and the new ones must reach the same behaviour, from a group and from a DM.
"""
from pathlib import Path
import re
import sqlite3
import sys
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, ".")
import aliases
import hub_resolver
import monitors
import subscription
import owner
from tests.helpers import make_bot, make_chat, make_context, make_message, make_update, make_user
from tests.handler_helpers import insert_premium

HUB, OWNER = "-100123", 555
OLD_NAMES = ("setalias", "removealias", "listaliases", "addmonitor", "removemonitor", "listmonitors",
             "allgroups", "allchannels", "status")


def group_call(args, chat_id=-100123):
    chat = make_chat(chat_id=chat_id, chat_type="supergroup")
    msg = make_message(chat=chat)
    return make_update(chat=chat, message=msg), make_context(bot=make_bot(), args=args), msg


def rows(db_path, query):
    conn = sqlite3.connect(db_path)
    out = conn.execute(query).fetchall()
    conn.close()
    return out


class TestOldNamesAreGone:
    def test_none_of_them_is_a_command_any_more(self):
        main_text = Path("main.py").read_text(encoding="utf-8")
        registered = set(re.findall(r'CommandHandler\("([a-z]+)"', main_text))
        assert registered.isdisjoint(OLD_NAMES), registered & set(OLD_NAMES)
        assert {"alias", "monitor", "allchats", "plan"} <= registered

    def test_none_of_them_is_registered_for_the_dm_group_picker(self):
        assert set(hub_resolver.HUB_COMMAND_REGISTRY).isdisjoint(OLD_NAMES)
        assert {"alias", "monitor", "plan"} <= set(hub_resolver.HUB_COMMAND_REGISTRY)

    def test_no_help_text_or_reply_still_sends_people_to_an_old_name(self):
        pattern = re.compile(r"/(" + "|".join(OLD_NAMES) + r")\b")
        offenders = []
        for path in Path(".").glob("*.py"):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#")[0] if line.lstrip().startswith("#") else line
                if pattern.search(code) and "replaces" not in code and "old name" not in code:
                    offenders.append(f"{path}:{n}: {line.strip()[:90]}")
        assert offenders == []


class TestAlias:
    async def test_add_list_remove_round_trip(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        bot = make_bot()
        bot.get_chat = AsyncMock(return_value=MagicMock(title="Kids", type="supergroup"))
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        for args in (["add", "-100999", "kids"],):
            upd, ctx, msg = group_call(args)
            ctx.bot = bot
            await aliases.alias_command(upd, ctx)
        assert rows(db_path, "SELECT alias, chat_id FROM sub_chats WHERE alias IS NOT NULL") == [("kids", "-100999")]
        upd, ctx, msg = group_call(["list"])
        ctx.bot = bot
        await aliases.alias_command(upd, ctx)
        assert "kids" in msg.reply_text.call_args.args[0]
        upd, ctx, msg = group_call(["remove", "kids"])
        ctx.bot = bot
        await aliases.alias_command(upd, ctx)
        assert rows(db_path, "SELECT alias FROM sub_chats WHERE alias IS NOT NULL") == []

    async def test_without_a_valid_action_the_usage_is_shown_and_nothing_changes(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        for args in ([], ["frobnicate"], ["kids"]):
            upd, ctx, msg = group_call(args)
            await aliases.alias_command(upd, ctx)
            assert "/alias add" in msg.reply_text.call_args.args[0]
        assert rows(db_path, "SELECT * FROM sub_chats") == []

    async def test_the_action_word_is_case_insensitive_and_has_short_forms(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        for word in ("LIST", "ls"):
            upd, ctx, msg = group_call([word])
            await aliases.alias_command(upd, ctx)
            assert "No aliases" in msg.reply_text.call_args.args[0]

    async def test_free_group_is_told_it_is_pro(self, db_path):
        upd, ctx, msg = group_call(["list"], chat_id=-100777)
        await aliases.alias_command(upd, ctx)
        assert "PRO" in msg.reply_text.call_args.args[0]

    async def test_dm_picker_remembers_the_whole_command_and_the_replay_runs_it(self, db_path):
        for cid, name in (("-100111", "Football"), ("-100222", "Basketball")):
            insert_premium(db_path, chat_id=cid)
            conn = sqlite3.connect(db_path)
            conn.execute("UPDATE all_groups SET chat_name=? WHERE chat_id=?", (name, cid))
            conn.execute("INSERT INTO sub_chats (chat_id, alias, owner_chat_id) VALUES (?, ?, ?)", (f"-9{cid[-3:]}", f"a{cid[-3:]}", cid))
            conn.commit(); conn.close()
        bot = make_bot()
        bot.get_chat_member = AsyncMock(return_value=MagicMock(status="administrator"))
        dm = make_chat(chat_id=555555, chat_type="private")
        msg = make_message(chat=dm)
        ctx = make_context(bot=bot, args=["list"])
        await aliases.alias_command(make_update(chat=dm, message=msg), ctx)
        assert ctx.user_data["pending_hub_command"] == {"command": "alias", "args": ["list"]}
        keyboard = msg.reply_text.call_args.kwargs["reply_markup"]
        button = next(b for row in keyboard.inline_keyboard for b in row if b.text == "Football")
        query = MagicMock(data=button.callback_data, answer=AsyncMock(), edit_message_text=AsyncMock())
        query.message = make_message(chat=dm)
        upd2 = MagicMock(callback_query=query, message=None)
        await hub_resolver.hub_pick_callback_handler(upd2, ctx)
        reply = query.message.reply_text.call_args.args[0]
        assert "a111" in reply and "a222" not in reply


class TestMonitor:
    async def test_without_a_valid_action_the_usage_is_shown(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        for args in ([], ["watch"], ["-100999"]):
            upd, ctx, msg = group_call(args)
            await monitors.monitor_command(upd, ctx)
            assert "/monitor add" in msg.reply_text.call_args.args[0]

    async def test_list_on_a_pro_group_with_nothing_monitored(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        upd, ctx, msg = group_call(["list"])
        await monitors.monitor_command(upd, ctx)
        assert "No monitored" in msg.reply_text.call_args.args[0] or "monitor" in msg.reply_text.call_args.args[0].lower()

    async def test_add_without_a_chat_id_shows_the_new_syntax(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        upd, ctx, msg = group_call(["add"])
        await monitors.monitor_command(upd, ctx)
        assert "/monitor add" in msg.reply_text.call_args.args[0]

    async def test_remove_of_something_not_monitored_changes_nothing(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        upd, ctx, msg = group_call(["remove", "-100555"])
        await monitors.monitor_command(upd, ctx)
        assert rows(db_path, "SELECT * FROM sub_chats") == []

    async def test_free_group_is_told_it_is_pro(self, db_path):
        upd, ctx, msg = group_call(["list"], chat_id=-100777)
        await monitors.monitor_command(upd, ctx)
        assert "PRO" in msg.reply_text.call_args.args[0]


class TestAllChats:
    async def call(self, args, user_id=OWNER, chat_type="private"):
        chat = make_chat(chat_id=-999 if chat_type != "private" else 999, chat_type=chat_type)
        msg = make_message(chat=chat)
        upd = make_update(chat=chat, user=make_user(user_id=user_id), message=msg)
        with patch("subscription.OWNER_USER_IDS", {OWNER}):
            await owner.allchats_command(upd, make_context(args=args))
        return msg

    def seed(self, db_path):
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-1','Football','PRO','public')")
        conn.execute("INSERT INTO all_groups (chat_id, chat_name, type, visibility) VALUES ('-2','Basketball','FREE','private')")
        conn.execute("INSERT INTO all_channels (chat_id, chat_name, visibility) VALUES ('-3','News','public')")
        conn.commit(); conn.close()

    async def test_groups_by_default(self, db_path):
        self.seed(db_path)
        text = (await self.call([])).reply_text.call_args.args[0]
        assert "Football" in text and "Basketball" in text and "News" not in text

    async def test_pro_filter(self, db_path):
        self.seed(db_path)
        text = (await self.call(["-pro"])).reply_text.call_args.args[0]
        assert "Football" in text and "Basketball" not in text

    async def test_channels_with_c(self, db_path):
        self.seed(db_path)
        text = (await self.call(["-c"])).reply_text.call_args.args[0]
        assert "News" in text and "Football" not in text

    async def test_an_unknown_option_is_refused_and_lists_nothing(self, db_path):
        self.seed(db_path)
        text = (await self.call(["-zzz"])).reply_text.call_args.args[0]
        assert "Unknown option" in text and "Football" not in text

    async def test_a_non_owner_gets_silence_and_a_group_gets_the_dm_only_message(self, db_path):
        self.seed(db_path)
        assert (await self.call([], user_id=1)).reply_text.await_count == 0
        text = (await self.call([], chat_type="supergroup")).reply_text.call_args.args[0]
        assert "/allchats" in text and "DM" in text


class TestPlan:
    async def test_plan_reports_the_tier(self, db_path):
        insert_premium(db_path, chat_id=HUB)
        upd, ctx, msg = group_call([])
        await subscription.plan_command(upd, ctx)
        text = msg.reply_text.call_args.args[0]
        assert "Plan" in text and "PRO" in text
