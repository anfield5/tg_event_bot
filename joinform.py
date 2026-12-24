"""
Join form (PRO feature "join_form"): a person answers a few questions with the bot BEFORE being let into a group / channel.

The flow (a bot cannot add anybody to a chat and cannot write to a person first - so the person opens a link, and the bot
answers with an invitation):
  1. An admin writes the hub's ONE form: /joinform add "Question" [choice1;choice2;...]  (list / remove / edit / reorder / preview).
  2. /joinlink <main | alias | chat id> makes a ONE-TIME link  t.me/<bot>?start=jf_<token>  for that chat. The admin sends it.
  3. The person opens it (Start). The first person to open it owns it; nobody else can use it. The bot asks the questions one by one
     (free text, or buttons for a question with choices). Progress is in the database, so a restart or a pause loses nothing and
     opening the link again continues where the person stopped.
  4. After the last answer the bot creates a one-time (member_limit 1) invitation to the chosen chat and sends it. The link is then
     used up. If the invitation cannot be made (the bot lost its rights there), the answers are kept, the admin is told, and opening
     the link again retries the invitation.
Languages (uk / en / es): the form has ONE source language - /joinform lang - the language its questions are written in. When
the person opens the link they pick their language; if it differs, the question and its buttons are shown translated (Gemini, see
translator.py; friendly tone). Translations are cached in join_form_questions.translations, made when a question is added or
edited, and lazily if one is missing; if translating fails the person simply sees the original text. Answers are always stored
and sent to the sheet in the SOURCE language of the question (a button answer is the original choice, whatever language was shown).
Answers: SQLite is the record (join_form_responses, one row per answer); with a bound sheet a row also goes to the JoinForm tab
(columns = the question texts, new questions add columns). A failed sheet write is only logged - the answers stay in SQLite.
"""
import asyncio
import json
import re
import secrets
import time
from datetime import datetime, timedelta

from gspread.exceptions import WorksheetNotFound
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from config import logger, ICON_ADMIN_ONLY, ICON_WARNING
from db import get_connection, get_setting, set_setting
from joinform_i18n import LANGS, DEFAULT_LANG, tr, guess_lang
import translator
from translator import TranslatorError
from hub_resolver import resolve_hub_chat_id, register_hub_command
from sheets import get_sheet_for_chat, open_spreadsheet
from subscription import require_feature, feature_available
from utils import is_real_admin, now2ddmmyy

FEATURE = "join_form"
MAX_QUESTIONS = 4
MAX_FORMS = 5
DEFAULT_FORM = "default"
FORM_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,20}$")
MAX_QUESTION_LEN = 200
MAX_CHOICES = 8
MAX_CHOICE_LEN = 40
MAX_ANSWER_LEN = 300
INVITE_TTL_HOURS = 72
SHEET_TAB = "JoinForm"
SHEET_BASE = ["TIMESTAMP", "USER_ID", "USERNAME", "NAME", "JOINED_TO"]
START_PREFIX = "jf_"
CALLBACK_PREFIX = "jfc_"
LANG_PREFIX = "jfl_"
LANG_KEY = "joinform.lang"           # bot_settings, scope = the hub: the language the form's questions are written in
MAX_TRANSLATED_CHOICE_LEN = 2 * MAX_CHOICE_LEN
_FAILED_RETRY_SECONDS = 300          # after a failed translation, do not hammer the API for this long
_translation_failed_until: dict = {}
LANGUAGE_PROMPT = "🌐 Choose your language / Оберіть мову / Elige tu idioma"

FORM_USAGE = (
    "A group can have several forms: put @name right after /joinform (not needed while there is one).\n"
    "/joinform forms                               - the forms of this group\n"
    "/joinform new <name>   |   /joinform drop <name>\n"
    "/joinform [@form] lang uk|en|es               - the language you write the questions in (set it first)\n"
    "/joinform [@form] list\n"
    "/joinform [@form] add \"Question\"             - a question with a free-text answer\n"
    "/joinform [@form] add \"Question\" yes;no;maybe  - a question answered with buttons (2-8 choices, separated by ;)\n"
    "/joinform [@form] edit <n> \"New text\"        - change the text of question n\n"
    "/joinform [@form] remove <n>\n"
    "/joinform [@form] reorder <n> <m>             - swap questions n and m\n"
    "/joinform [@form] preview [uk|en|es]          - the form as a person sees it (in that language, translated)\n"
    "/joinform [@form] retranslate                 - make the translations again\n"
    "/joinform [@form] answers [n]                 - the latest n (default 5) filled-in forms"
)
LINK_USAGE = (
    "/joinlink <main | alias | chat id> [-form name]  - a ONE-TIME link for one person; after the form they get an invitation to that chat\n"
    "/joinlink -open [-form name] [-max N]            - a SHARED link for everybody (post it in a group): the form only, no invitation\n"
    "/joinlink list                                   - the latest links and their state\n"
    "/joinlink revoke <token>                         - make an unused (or shared) link stop working"
)


# ---------------------------------------------------------------------------
# The form (database)
# ---------------------------------------------------------------------------
# --- the hub's forms -------------------------------------------------------------------------------------------------
def list_forms(hub_chat_id) -> list:
    """[(id, name)] - the hub's forms, oldest first."""
    with get_connection() as conn:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT id, name FROM join_forms WHERE hub_chat_id = ? ORDER BY id", (str(hub_chat_id),)).fetchall()]


def form_id_by_name(hub_chat_id, name: str):
    wanted = (name or "").strip().lower()
    return next((fid for fid, n in list_forms(hub_chat_id) if n.lower() == wanted), None)


def form_name(form_id) -> str:
    with get_connection() as conn:
        r = conn.execute("SELECT name FROM join_forms WHERE id = ?", (form_id,)).fetchone()
    return r[0] if r else DEFAULT_FORM


def create_form(hub_chat_id, name: str) -> int:
    with get_connection() as conn:
        conn.execute("INSERT OR IGNORE INTO join_forms (hub_chat_id, name, created_at) VALUES (?, ?, ?)",
                     (str(hub_chat_id), name, now2ddmmyy()))
        conn.commit()
    return form_id_by_name(hub_chat_id, name)


def implicit_form_id(hub_chat_id):
    """The form a command without @name means: the only one, or "default". None when the hub has no forms yet."""
    forms = list_forms(hub_chat_id)
    if len(forms) == 1:
        return forms[0][0]
    return next((fid for fid, n in forms if n == DEFAULT_FORM), None)


def pick_form(hub_chat_id, name=None, create: bool = False):
    """-> (form_id, None) or (None, error text). `name` is what came after @ ; without it the hub's only (or default) form."""
    if name:
        fid = form_id_by_name(hub_chat_id, name)
        if fid is None:
            names = ", ".join(n for _i, n in list_forms(hub_chat_id)) or "none yet"
            return None, f"No form '{name}' here (forms: {names}). Create it with /joinform new {name}"
        return fid, None
    fid = implicit_form_id(hub_chat_id)
    if fid is not None:
        return fid, None
    forms = list_forms(hub_chat_id)
    if forms:
        return None, "This group has several forms - say which one: put @name right after the command, e.g. /joinform @" + forms[0][1] + " list. See /joinform forms."
    return (create_form(hub_chat_id, DEFAULT_FORM), None) if create else (None, None)


def get_questions(hub_chat_id, form_id=None) -> list:
    """[{id, position, question, choices (list or None), form_id}], in order. `form_id` None = the hub's only / default form."""
    form_id = form_id if form_id is not None else implicit_form_id(hub_chat_id)
    if form_id is None:
        return []
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT id, position, question, choices, translations FROM join_form_questions WHERE form_id = ? ORDER BY position, id",
            (form_id,),
        ).fetchall()
    return [{"id": r[0], "position": r[1], "question": r[2], "choices": json.loads(r[3]) if r[3] else None,
             "translations": json.loads(r[4]) if r[4] else {}, "form_id": form_id} for r in rows]


def _lang_key(form_id) -> str:
    """bot_settings key of a form's source language: the default form keeps the original key."""
    name = form_name(form_id) if form_id is not None else DEFAULT_FORM
    return LANG_KEY if name == DEFAULT_FORM else f"{LANG_KEY}:{name}"


def stored_form_lang(hub_chat_id, form_id=None):
    """The language the admin set with /joinform lang, or None if they never did."""
    form_id = form_id if form_id is not None else implicit_form_id(hub_chat_id)
    value = get_setting(str(hub_chat_id), _lang_key(form_id))
    return value if value in LANGS else None


def form_lang(hub_chat_id, form_id=None) -> str:
    return stored_form_lang(hub_chat_id, form_id) or DEFAULT_LANG


def set_form_lang(hub_chat_id, lang: str, by_user_id=None, form_id=None) -> None:
    """Sets the source language. The cached translations were made FROM the old language, so they are dropped."""
    if form_id is None:
        form_id = implicit_form_id(hub_chat_id)
    if form_id is None:
        form_id = create_form(hub_chat_id, DEFAULT_FORM)
    set_setting(str(hub_chat_id), _lang_key(form_id), lang, by_user_id)
    with get_connection() as conn:
        conn.execute("UPDATE join_form_questions SET translations = NULL WHERE form_id = ?", (form_id,))
        conn.commit()


def drop_form(hub_chat_id, form_id) -> None:
    """Deletes a form with its questions; links that were not used yet stop working. Given answers stay (they carry the question text)."""
    with get_connection() as conn:
        conn.execute("DELETE FROM join_form_questions WHERE form_id = ?", (form_id,))
        conn.execute("UPDATE join_form_links SET status = 'revoked' WHERE form_id = ? AND status IN ('new', 'open')", (form_id,))
        conn.execute("DELETE FROM bot_settings WHERE scope = ? AND key = ?", (str(hub_chat_id), _lang_key(form_id)))
        conn.execute("DELETE FROM join_forms WHERE id = ?", (form_id,))
        conn.commit()


def _store_translations(question_id: int, translations: dict) -> None:
    with get_connection() as conn:
        conn.execute("UPDATE join_form_questions SET translations = ? WHERE id = ?",
                     (json.dumps(translations, ensure_ascii=False) if translations else None, question_id))
        conn.commit()


async def ensure_translations(hub_chat_id, q: dict, langs=None, force: bool = False) -> dict:
    """Makes sure question `q` has a cached translation into each language in `langs` (default: both others).
    -> {lang: True | the reason it could not be made}. Failures are remembered for a few minutes so a dead API is not hammered."""
    source = form_lang(hub_chat_id, q.get("form_id"))
    have = {} if force else dict(q.get("translations") or {})
    status = {}
    for lang in (langs or [l for l in LANGS if l != source]):
        if lang == source:
            continue
        if lang in have:
            status[lang] = True
            continue
        key = (q["id"], lang)
        if not force and _translation_failed_until.get(key, 0) > time.time():
            status[lang] = "the translation service failed a moment ago"
            continue
        try:
            out = await translator.translate_texts([q["question"]] + list(q["choices"] or []), source, lang)
            if any(len(c) > MAX_TRANSLATED_CHOICE_LEN for c in out[1:]):
                raise TranslatorError("a translated choice was too long for a button")
        except TranslatorError as e:
            _translation_failed_until[key] = time.time() + _FAILED_RETRY_SECONDS
            logger.warning(f"Join form: no {lang} translation for question {q['id']}: {e}")
            status[lang] = str(e)
            continue
        have[lang] = {"q": out[0], "choices": out[1:] or None}
        status[lang] = True
    _store_translations(q["id"], have)
    q["translations"] = have
    return status


async def localized(link_or_hub, lang: str, q: dict):
    """(text, buttons) of question `q` as a person who reads `lang` sees it - the original text when no translation exists."""
    hub = link_or_hub["hub"] if isinstance(link_or_hub, dict) else str(link_or_hub)
    if not lang or lang == form_lang(hub, q.get("form_id")):
        return q["question"], q["choices"]
    if lang not in (q.get("translations") or {}):
        await ensure_translations(hub, q, langs=[lang])
    t = (q.get("translations") or {}).get(lang)
    if not t:
        return q["question"], q["choices"]
    if q["choices"]:
        if not t.get("choices") or len(t["choices"]) != len(q["choices"]):
            return q["question"], q["choices"]
        return t["q"], t["choices"]
    return t["q"], None


def _renumber(conn, form_id) -> None:
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM join_form_questions WHERE form_id = ? ORDER BY position, id", (form_id,)).fetchall()]
    for pos, qid in enumerate(ids, start=1):
        conn.execute("UPDATE join_form_questions SET position = ? WHERE id = ?", (pos, qid))


def add_question(hub_chat_id, text: str, choices=None, form_id=None) -> int:
    """-> the new question's id. Without `form_id` it goes to the hub's only / default form (made if there is none)."""
    if form_id is None:
        form_id = implicit_form_id(hub_chat_id) or create_form(hub_chat_id, DEFAULT_FORM)
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO join_form_questions (hub_chat_id, position, question, choices, form_id) VALUES (?, 999999, ?, ?, ?)",
            (str(hub_chat_id), text, json.dumps(choices, ensure_ascii=False) if choices else None, form_id),
        )
        _renumber(conn, form_id)
        conn.commit()
        return cur.lastrowid


def remove_question(hub_chat_id, n: int, form_id=None) -> bool:
    questions = get_questions(hub_chat_id, form_id)
    if not 1 <= n <= len(questions):
        return False
    with get_connection() as conn:
        conn.execute("DELETE FROM join_form_questions WHERE id = ?", (questions[n - 1]["id"],))
        _renumber(conn, questions[0]["form_id"])
        conn.commit()
    return True


def edit_question(hub_chat_id, n: int, text: str, choices=None, form_id=None) -> bool:
    questions = get_questions(hub_chat_id, form_id)
    if not 1 <= n <= len(questions):
        return False
    with get_connection() as conn:
        conn.execute(
            "UPDATE join_form_questions SET question = ?, choices = ?, translations = NULL WHERE id = ?",
            (text, json.dumps(choices, ensure_ascii=False) if choices else None, questions[n - 1]["id"]),
        )
        conn.commit()
    return True


def swap_questions(hub_chat_id, n: int, m: int, form_id=None) -> bool:
    questions = get_questions(hub_chat_id, form_id)
    if not (1 <= n <= len(questions) and 1 <= m <= len(questions)):
        return False
    a, b = questions[n - 1], questions[m - 1]
    with get_connection() as conn:
        conn.execute("UPDATE join_form_questions SET position = ? WHERE id = ?", (b["position"], a["id"]))
        conn.execute("UPDATE join_form_questions SET position = ? WHERE id = ?", (a["position"], b["id"]))
        conn.commit()
    return True


_QUOTED = re.compile(r'^\s*["“„«](.+?)["”“»]\s*(.*)$', re.S)


def parse_question(rest: str):
    """`"Text" a;b;c` or just `Text` -> (text, choices or None, None) or (None, None, error)."""
    rest = (rest or "").strip()
    if not rest:
        return None, None, "Write the question after the command."
    m = _QUOTED.match(rest)
    text, tail = (m.group(1).strip(), m.group(2).strip()) if m else (rest, "")
    if not text:
        return None, None, "The question is empty."
    if len(text) > MAX_QUESTION_LEN:
        return None, None, f"A question can be up to {MAX_QUESTION_LEN} characters."
    choices = None
    if tail:
        choices = [c.strip() for c in tail.split(";") if c.strip()]
        if not 2 <= len(choices) <= MAX_CHOICES:
            return None, None, f"A question with buttons needs 2-{MAX_CHOICES} choices, separated by ;"
        if any(len(c) > MAX_CHOICE_LEN for c in choices):
            return None, None, f"A choice can be up to {MAX_CHOICE_LEN} characters."
        if len({c.lower() for c in choices}) != len(choices):
            return None, None, "The choices must differ from each other."
    return text, choices, None


ANSWERS_DEFAULT = 5
ANSWERS_MAX = 15
_ANSWER_CUT = 200


def recent_answers(hub: str, limit: int = ANSWERS_DEFAULT, form_id=None):
    """[(user_id, answered_at, target_chat_id, [(question_text, answer), ...])] - the hub's latest filled-in forms
    (of one form when `form_id` is given). A shared link itself holds no answers - its sessions do."""
    with get_connection() as conn:
        links = conn.execute(
            "SELECT token, user_id, answered_at, target_chat_id FROM join_form_links "
            "WHERE hub_chat_id = ? AND status IN ('answered', 'done') AND (? IS NULL OR form_id = ?) "
            "ORDER BY rowid DESC LIMIT ?", (hub, form_id, form_id, limit)).fetchall()
        result = []
        for token, user_id, answered_at, target in links:
            rows = conn.execute(
                "SELECT question_text, answer FROM join_form_responses WHERE token = ? ORDER BY id", (token,)).fetchall()
            result.append((user_id, answered_at, target, rows))
    return result


def build_answers_text(items) -> str:
    """Plain text, cut to fit one Telegram message."""
    if not items:
        return "Nobody has filled the form in yet."
    blocks = []
    for user_id, answered_at, target, rows in items:
        lines = [f"👤 user {user_id} - {answered_at or 'no date'}"]
        lines += [f"   {q}\n   → {(a or '')[:_ANSWER_CUT]}" for q, a in rows]
        blocks.append("\n".join(lines))
    text = f"The latest {len(items)} filled-in form(s):\n\n" + "\n\n".join(blocks)
    return text if len(text) <= 3900 else text[:3880] + "\n... (cut - ask for fewer)"


def _describe(questions, lang_note: str = "", at: str = "") -> str:
    if not questions:
        return f"The form has no questions yet. Add one with /joinform {at}add \"Question\"."
    lines = []
    for i, q in enumerate(questions, start=1):
        lines.append(f"{i}. {q['question']}" + (f"\n   buttons: {' | '.join(q['choices'])}" if q["choices"] else "   (free text)"))
    return (lang_note + "\n\n" if lang_note else "") + "\n".join(lines)


def _lang_label(lang: str) -> str:
    flag, name = LANGS[lang]
    return f"{flag} {name}"


def _lang_note(hub: str, form_id=None) -> str:
    stored = stored_form_lang(hub, form_id)
    if stored:
        return f"Written in: {_lang_label(stored)}"
    return f"Written in: {_lang_label(DEFAULT_LANG)} (not set yet - /joinform lang uk|en|es)"


def _translation_note(status: dict) -> str:
    """One line for the admin: which translations exist, which failed and why."""
    if not status:
        return ""
    ok = [l for l, v in status.items() if v is True]
    bad = {l: v for l, v in status.items() if v is not True}
    lines = []
    if ok:
        lines.append("🌐 Translated into: " + ", ".join(_lang_label(l) for l in ok))
    for l, why in bad.items():
        lines.append(f"{ICON_WARNING} No {_lang_label(l)} translation ({why}). People who pick it see the original until /joinform retranslate works.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Links (database)
# ---------------------------------------------------------------------------
def _link(token: str):
    with get_connection() as conn:
        r = conn.execute(
            "SELECT token, hub_chat_id, target_chat_id, created_by, created_at, status, user_id, lang, form_id, kind, parent_token, max_uses "
            "FROM join_form_links WHERE token = ?",
            (token,),
        ).fetchone()
    if not r:
        return None
    link = dict(zip(("token", "hub", "target", "created_by", "created_at", "status", "user_id", "lang", "form_id", "kind", "parent", "max_uses"), r))
    if link["form_id"] is None:                      # a link made before the forms existed
        link["form_id"] = implicit_form_id(link["hub"])
    link["kind"] = link["kind"] or "single"
    return link


def _set_link(token: str, **fields) -> None:
    with get_connection() as conn:
        conn.execute(
            f"UPDATE join_form_links SET {', '.join(k + ' = ?' for k in fields)} WHERE token = ?", (*fields.values(), token))
        conn.commit()


def _answers(token: str) -> dict:
    with get_connection() as conn:
        rows = conn.execute("SELECT question_id, question_text, answer FROM join_form_responses WHERE token = ? ORDER BY id", (token,)).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _next_question(link):
    """The first question of the link's form that this link has no answer to yet, or None."""
    done = _answers(link["token"])
    for q in get_questions(link["hub"], link["form_id"]):
        if q["id"] not in done:
            return q
    return None


def _resolve_target(hub: str, value: str):
    """main / an alias / a chat id this hub knows -> (chat_id, label) or (None, error)."""
    low = value.strip().lower()
    if low == "main" or value.strip() == hub:
        return hub, "main"
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT chat_id, alias, chat_name FROM hub_chats WHERE owner_chat_id = ? OR owner_chat_id IS NULL", (hub,)).fetchall()
    for cid, alias, name in rows:
        if (alias and alias.lower() == low) or str(cid) == value.strip():
            return str(cid), alias or name or str(cid)
    aliases = ", ".join(sorted(a.lower() for _c, a, _n in rows if a)) or "none yet"
    return None, f"No chat '{value}' here. Use main, an alias from /alias list or a chat id this group knows (aliases: {aliases})."


async def _can_invite(bot, chat_id):
    """(True, title) when the bot may make invitation links in that chat, else (False, why)."""
    try:
        chat = await bot.get_chat(int(chat_id))
        member = await bot.get_chat_member(int(chat_id), bot.id)
    except Exception as e:
        return False, f"I can't reach that chat: {e}"
    title = getattr(chat, "title", None) or str(chat_id)
    if member.status == "creator" or (member.status == "administrator" and getattr(member, "can_invite_users", False)):
        return True, title
    return False, f"I need to be an admin of {title} with the 'Invite users' right to make invitations."


# ---------------------------------------------------------------------------
# Admin commands
# ---------------------------------------------------------------------------
async def _admin_gate(update, context, command, override_chat_id):
    hub = await resolve_hub_chat_id(update, context, command, override_chat_id)
    if hub is None:
        return None
    if not await is_real_admin(context.bot, hub, update.effective_user, message=update.message):
        await update.message.reply_text(f"{ICON_ADMIN_ONLY} Only admins can use /{command}.")
        return None
    if not await require_feature(update, FEATURE, f"/{command}", hub):
        return None
    return str(hub)


@register_hub_command("joinform")
async def joinform_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """/joinform [@form] lang | list | add | edit | remove | reorder | preview | retranslate | answers, and forms | new | drop.
    A group can have several forms; @name picks one (not needed while there is only one). See the module docstring."""
    hub = await _admin_gate(update, context, "joinform", override_chat_id)
    if hub is None:
        return
    reply = update.message.reply_text
    text = (update.message.text or "").split(None, 1)
    tail = text[1] if len(text) > 1 else ""
    form_name_given = None
    if tail.startswith("@"):
        first, _, tail = tail.partition(" ")
        form_name_given = first[1:]
        tail = tail.strip()
    parts = ["/joinform"] + tail.split(None, 1)
    sub = parts[1].lower() if len(parts) > 1 else ""
    rest = parts[2] if len(parts) > 2 else ""

    # --- the forms themselves -------------------------------------------------------------------------------------
    if sub == "forms":
        forms = list_forms(hub)
        if not forms:
            await reply("No forms yet. The first /joinform add or /joinform lang makes the 'default' one; more with /joinform new <name>.")
            return
        lines = [f"@{name}  -  {len(get_questions(hub, fid))} question(s), written in {_lang_label(form_lang(hub, fid))}"
                 + ("" if stored_form_lang(hub, fid) else " (language not set)") for fid, name in forms]
        await reply("The forms of this group:\n\n" + "\n".join(lines) + "\n\nWork on one with /joinform @name list | add | lang ...")
        return
    if sub == "new":
        name = rest.strip().lstrip("@")
        if not FORM_NAME_RE.match(name):
            await reply(f"{ICON_WARNING} A form name is 1-20 letters, digits or _ , e.g. /joinform new kids")
        elif form_id_by_name(hub, name) is not None:
            await reply(f"{ICON_WARNING} There is a form called '{name}' already.")
        elif len(list_forms(hub)) >= MAX_FORMS:
            await reply(f"{ICON_WARNING} A group can have {MAX_FORMS} forms - drop one first (/joinform drop <name>).")
        else:
            create_form(hub, name)
            await reply(f"✅ Form '{name}' created. Set its language and add questions: /joinform @{name} lang uk, /joinform @{name} add \"Question\"")
        return
    if sub == "drop":
        fid = form_id_by_name(hub, rest.strip().lstrip("@"))
        if fid is None:
            await reply(f"{ICON_WARNING} No such form. See /joinform forms.")
        else:
            drop_form(hub, fid)
            await reply(f"✅ Form '{rest.strip().lstrip('@')}' dropped with its questions; its links that nobody used yet no longer work. Answers already given are kept.")
        return

    # --- everything else works on ONE form --------------------------------------------------------------------------
    if sub == "answers":
        fid = None
        if form_name_given:
            fid, error = pick_form(hub, form_name_given)
            if error:
                await reply(f"{ICON_WARNING} {error}")
                return
        wanted = rest.strip()
        if wanted and not (wanted.isdigit() and 1 <= int(wanted) <= ANSWERS_MAX):
            await reply(f"{ICON_WARNING} Give a number from 1 to {ANSWERS_MAX}, e.g. /joinform answers 10")
            return
        await reply(build_answers_text(recent_answers(hub, int(wanted) if wanted else ANSWERS_DEFAULT, fid)))
        return

    writes = sub in ("lang", "add")
    fid, error = pick_form(hub, form_name_given, create=writes)
    if error:
        await reply(f"{ICON_WARNING} {error}")
        return
    questions = get_questions(hub, fid)
    at = f"@{form_name(fid)} " if fid is not None and len(list_forms(hub)) > 1 else ""

    if sub == "lang":
        wanted = rest.strip().lower()
        if not wanted:
            await reply(f"{_lang_note(hub, fid)}\n\nChange it with /joinform {at}lang uk|en|es")
        elif wanted not in LANGS:
            await reply(f"{ICON_WARNING} Choose one of: uk, en, es.")
        else:
            changed = stored_form_lang(hub, fid) != wanted
            set_form_lang(hub, wanted, update.effective_user.id, fid)
            note = ("\nThe questions already in the form are now taken as written in this language - their old translations were dropped "
                    "and are made again when needed." if changed and questions else "")
            await reply(f"✅ The questions are written in {_lang_label(wanted)}.{note}")
    elif sub == "retranslate":
        if not questions:
            await reply(f"{ICON_WARNING} The form has no questions yet.")
            return
        notes = []
        for i, q in enumerate(questions, start=1):
            notes.append(f"{i}. " + (_translation_note(await ensure_translations(hub, q, force=True)) or "-"))
        await reply("\n".join(notes))
    elif sub in ("list", "preview"):
        head = "The form a person sees:" if sub == "preview" else "The join form:"
        if at:
            head = head.replace("form", f"form @{form_name(fid)}", 1)
        shown, lang = questions, None
        if sub == "preview" and rest.strip():
            lang = rest.strip().lower()
            if lang not in LANGS:
                await reply(f"{ICON_WARNING} Choose one of: uk, en, es.")
                return
            shown = []
            for q in questions:
                text_, choices = await localized(hub, lang, q)
                shown.append({**q, "question": text_, "choices": choices})
            head = f"The form a person sees in {_lang_label(lang)}:"
        await reply(f"{head}\n\n{_describe(shown, _lang_note(hub, fid) if lang is None else '', at)}")
    elif sub == "add":
        if len(questions) >= MAX_QUESTIONS:
            await reply(f"{ICON_WARNING} The form has {MAX_QUESTIONS} questions already - remove one first.")
            return
        if not questions and stored_form_lang(hub, fid) is None:
            await reply(f"{ICON_WARNING} First choose the language you write the questions in: /joinform {at}lang uk|en|es")
            return
        text_, choices, error = parse_question(rest)
        if error:
            await reply(f"{ICON_WARNING} {error}\n\n{FORM_USAGE}")
            return
        qid = add_question(hub, text_, choices, fid)
        added = next(q for q in get_questions(hub, fid) if q["id"] == qid)
        note = _translation_note(await ensure_translations(hub, added))
        await reply(f"✅ Added as question {len(questions) + 1}.\n\n{_describe(get_questions(hub, fid), _lang_note(hub, fid), at)}" + (f"\n\n{note}" if note else ""))
    elif sub in ("remove", "edit", "reorder"):
        nums = rest.split(None, 1)
        if not nums or not nums[0].isdigit():
            await reply(f"{ICON_WARNING} Give the question number.\n\n{FORM_USAGE}")
            return
        n = int(nums[0])
        note = ""
        if sub == "remove":
            ok = remove_question(hub, n, fid)
        elif sub == "reorder":
            m = nums[1].strip() if len(nums) > 1 else ""
            if not m.isdigit():
                await reply(f"{ICON_WARNING} Give the two question numbers.\n\n{FORM_USAGE}")
                return
            ok = swap_questions(hub, n, int(m), fid)
        else:
            text_, choices, error = parse_question(nums[1] if len(nums) > 1 else "")
            if error:
                await reply(f"{ICON_WARNING} {error}\n\n{FORM_USAGE}")
                return
            ok = edit_question(hub, n, text_, choices, fid)
            if ok:
                edited = get_questions(hub, fid)[n - 1]
                note = _translation_note(await ensure_translations(hub, edited))
        if not ok:
            await reply(f"{ICON_WARNING} There is no such question (the form has {len(questions)}).")
            return
        await reply(f"✅ Done.\n\n{_describe(get_questions(hub, fid), _lang_note(hub, fid), at)}" + (f"\n\n{note}" if note else ""))
    else:
        await reply(f"{ICON_WARNING} /joinform what?\n\n{FORM_USAGE}")


def _take_option(args: list, name: str):
    """Removes `name <value>` from `args` -> (value or None, rest). A flag without a value gives ('', rest)."""
    low = [a.lower() for a in args]
    if name not in low:
        return None, args
    i = low.index(name)
    value = args[i + 1] if i + 1 < len(args) else ""
    return value, args[:i] + args[i + 2:]


@register_hub_command("joinlink")
async def joinlink_command(update: Update, context: ContextTypes.DEFAULT_TYPE, override_chat_id: str = None):
    """/joinlink <target> [-form name] | -open [-form name] [-max N] | list | revoke <token>. See the module docstring."""
    hub = await _admin_gate(update, context, "joinlink", override_chat_id)
    if hub is None:
        return
    reply = update.message.reply_text
    args = list(context.args or [])
    if not args:
        await reply(f"{ICON_WARNING} Which kind of link?\n\n{LINK_USAGE}")
        return

    if args[0].lower() == "list":
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT token, target_chat_id, status, user_id, created_at, kind, form_id, max_uses, "
                "(SELECT COUNT(*) FROM join_form_links c WHERE c.parent_token = l.token) "
                "FROM join_form_links l WHERE hub_chat_id = ? AND kind != 'session' ORDER BY rowid DESC LIMIT 10",
                (hub,)).fetchall()
        if not rows:
            await reply("No links yet.")
            return
        many = len(list_forms(hub)) > 1
        lines = []
        for t, target, status, uid, created, kind, fid, max_uses, passed in rows:
            form = f" @{form_name(fid)}" if many and fid else ""
            if kind == "shared":
                lines.append(f"{t}  open{form}  [{status}]  {passed} filled in" + (f" of {max_uses}" if max_uses else "") + f"  ({created})")
            else:
                lines.append(f"{t}  ->  {target}{form}  [{status}]" + (f"  user {uid}" if uid else "") + f"  ({created})")
        await reply("The latest links:\n\n" + "\n".join(lines))
        return

    if args[0].lower() == "revoke":
        link = _link(args[1]) if len(args) > 1 else None
        if not link or link["hub"] != hub or link["kind"] == "session":
            await reply(f"{ICON_WARNING} No such link here.")
        elif link["status"] == "done":
            await reply(f"{ICON_WARNING} That link has been used already.")
        else:
            _set_link(link["token"], status="revoked")
            await reply("✅ The link no longer works." + (" People who already started keep going." if link["kind"] == "shared" else ""))
        return

    form_value, args = _take_option(args, "-form")
    max_value, args = _take_option(args, "-max")
    shared = any(a.lower() == "-open" for a in args)
    args = [a for a in args if a.lower() != "-open"]
    if form_value == "":
        await reply(f"{ICON_WARNING} -form needs the name of the form.\n\n{LINK_USAGE}")
        return
    fid, error = pick_form(hub, form_value)
    if error:
        await reply(f"{ICON_WARNING} {error}")
        return
    if fid is None or not get_questions(hub, fid):
        await reply(f"{ICON_WARNING} The form has no questions yet - add some with /joinform add first.")
        return
    max_uses = None
    if max_value is not None:
        if not shared:
            await reply(f"{ICON_WARNING} -max only goes with -open (how many people may fill the shared form in).")
            return
        if not max_value.isdigit() or not 1 <= int(max_value) <= 100000:
            await reply(f"{ICON_WARNING} -max needs a number, e.g. -max 50.")
            return
        max_uses = int(max_value)
    form_label = f" @{form_name(fid)}" if len(list_forms(hub)) > 1 else ""

    if shared:
        if args:
            await reply(f"{ICON_WARNING} A shared link has no target chat - leave '{args[0]}' out, or drop -open for a one-time link with an invitation.")
            return
        token = secrets.token_urlsafe(8)
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, created_by, created_at, status, form_id, kind, max_uses) "
                "VALUES (?, ?, '', ?, ?, 'open', ?, 'shared', ?)",
                (token, hub, str(update.effective_user.id), now2ddmmyy(), fid, max_uses),
            )
            conn.commit()
        await reply(
            f"✅ Shared link to the form{form_label}. Post it anywhere - everybody can fill the form in, once each, and nobody is "
            f"invited anywhere afterwards:\n\nhttps://t.me/{context.bot.username}?start={START_PREFIX}{token}"
            + (f"\n\nIt stops after {max_uses} people." if max_uses else "")
            + "\n\nSomebody who has already filled this form in is told so. /joinlink revoke <token> closes it.")
        return

    if not args:
        await reply(f"{ICON_WARNING} Where should the person be invited after the form? (or -open for a shared link with no invitation)\n\n{LINK_USAGE}")
        return
    target, label = _resolve_target(hub, args[0])
    if target is None:
        await reply(f"{ICON_WARNING} {label}")
        return
    ok, info = await _can_invite(context.bot, target)
    if not ok:
        await reply(f"{ICON_WARNING} {info}")
        return
    token = secrets.token_urlsafe(8)
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, created_by, created_at, status, form_id, kind) "
            "VALUES (?, ?, ?, ?, ?, 'new', ?, 'single')",
            (token, hub, target, str(update.effective_user.id), now2ddmmyy(), fid),
        )
        conn.commit()
    await reply(
        f"✅ One-time link to the form{form_label}; after it the person is invited to {info}:\n\n"
        f"https://t.me/{context.bot.username}?start={START_PREFIX}{token}\n\n"
        f"It works for the first person who opens it and nobody else."
    )


# ---------------------------------------------------------------------------
# The person's side
# ---------------------------------------------------------------------------
def _choice_keyboard(token: str, labels: list):
    return InlineKeyboardMarkup([[InlineKeyboardButton(c, callback_data=f"{CALLBACK_PREFIX}{token}_{i}")] for i, c in enumerate(labels)])


def _lang_keyboard(token: str):
    return InlineKeyboardMarkup([[InlineKeyboardButton(_lang_label(l), callback_data=f"{LANG_PREFIX}{token}_{l}")] for l in LANGS])


async def _ask_language(bot, chat_id, link) -> None:
    await bot.send_message(chat_id=chat_id, text=LANGUAGE_PROMPT, reply_markup=_lang_keyboard(link["token"]))


async def _ask(bot, chat_id, link, q: dict) -> None:
    questions = get_questions(link["hub"], link["form_id"])
    number = next((i for i, x in enumerate(questions, start=1) if x["id"] == q["id"]), 1)
    lang = link.get("lang") or DEFAULT_LANG
    text, buttons = await localized(link, lang, q)
    text = f"{tr(lang, 'question_n', n=number, total=len(questions))}\n\n{text}"
    if buttons:
        await bot.send_message(chat_id=chat_id, text=text, reply_markup=_choice_keyboard(link["token"], buttons))
    else:
        await bot.send_message(chat_id=chat_id, text=text + "\n\n" + tr(lang, "type_answer"))


def _enter_shared(shared: dict, user):
    """Somebody opened a SHARED link -> (their own session link, None), or (None, the text key to tell them why not).
    Each person gets a session row of their own (kind 'session'); everything after that is the ordinary one-person flow."""
    if not feature_available(shared["hub"], int(shared["created_by"] or 0), FEATURE):
        return None, "inactive"
    if not get_questions(shared["hub"], shared["form_id"]):
        return None, "no_questions"
    uid = str(user.id)
    with get_connection() as conn:
        if conn.execute("SELECT 1 FROM join_form_links WHERE form_id = ? AND user_id = ? AND status IN ('answered', 'done') LIMIT 1",
                        (shared["form_id"], uid)).fetchone():
            return None, "already_filled"
        mine = conn.execute("SELECT token FROM join_form_links WHERE parent_token = ? AND user_id = ? AND status = 'filling' LIMIT 1",
                            (shared["token"], uid)).fetchone()
        if mine:
            return _link(mine[0]), None
        if shared["max_uses"]:
            used = conn.execute("SELECT COUNT(*) FROM join_form_links WHERE parent_token = ?", (shared["token"],)).fetchone()[0]
            if used >= shared["max_uses"]:
                return None, "used"
        token = secrets.token_urlsafe(8)
        conn.execute(
            "INSERT INTO join_form_links (token, hub_chat_id, target_chat_id, created_by, created_at, status, user_id, form_id, kind, parent_token) "
            "VALUES (?, ?, '', ?, ?, 'filling', ?, ?, 'session', ?)",
            (token, shared["hub"], shared["created_by"], now2ddmmyy(), uid, shared["form_id"], shared["token"]))
        conn.commit()
    return _link(token), None


async def begin_form(update: Update, context: ContextTypes.DEFAULT_TYPE, token: str) -> None:
    """/start jf_<token>: the person opened a link."""
    reply = update.message.reply_text
    user = update.effective_user
    guess = guess_lang(user)
    link = _link(token)
    if not link or link["status"] == "revoked" or link["kind"] == "session":
        await reply(tr(guess, "bad_link"))
        return
    if link["kind"] == "shared":
        link, problem = _enter_shared(link, user)
        if link is None:
            await reply(tr(guess, problem))
            return
        token = link["token"]
    if link["user_id"] and link["user_id"] != str(user.id):
        await reply(tr(link.get("lang") or guess, "taken"))
        return
    if link["status"] == "done":
        await reply(tr(link.get("lang") or guess, "used"))
        return
    if not feature_available(link["hub"], int(link["created_by"] or 0), FEATURE):
        await reply(tr(link.get("lang") or guess, "inactive"))
        return
    if not get_questions(link["hub"], link["form_id"]):
        await reply(tr(link.get("lang") or guess, "no_questions"))
        return

    was_new = link["status"] == "new"
    if was_new:
        _set_link(token, status="filling", user_id=str(user.id))
        link["status"], link["user_id"] = "filling", str(user.id)
    if not link.get("lang"):
        await _ask_language(context.bot, update.effective_chat.id, link)      # the greeting follows the choice
        return
    if not was_new and link["status"] == "filling":
        await reply(tr(link["lang"], "continue"))

    q = _next_question(link)
    if q is None:                      # everything answered (a retry of the invitation)
        await _finish(context.bot, update.effective_chat.id, link, user)
    else:
        await _ask(context.bot, update.effective_chat.id, link, q)


async def language_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A tap on a language button: jfl_<token>_<uk|en|es>."""
    query = update.callback_query
    await query.answer()
    m = re.match(rf"^{LANG_PREFIX}([A-Za-z0-9_-]+)_(uk|en|es)$", query.data or "")
    link = _link(m.group(1)) if m else None
    if not link or link["status"] != "filling" or link["user_id"] != str(query.from_user.id):
        return
    lang = m.group(2)
    _set_link(link["token"], lang=lang)
    link["lang"] = lang
    try:
        await query.edit_message_text(f"✅ {_lang_label(lang)}")
    except Exception:
        pass
    chat_id = query.message.chat_id
    q = _next_question(link)
    if q is None:
        await _finish(context.bot, chat_id, link, query.from_user)
        return
    await context.bot.send_message(chat_id=chat_id, text=tr(lang, "continue" if _answers(link["token"]) else ("hello" if link["target"] else "hello_open")))
    await _ask(context.bot, chat_id, link, q)


def _active_link_of(user_id):
    """The link this person is filling in right now, or None."""
    with get_connection() as conn:
        r = conn.execute(
            "SELECT token FROM join_form_links WHERE user_id = ? AND status = 'filling' ORDER BY rowid DESC LIMIT 1", (str(user_id),)).fetchone()
    return _link(r[0]) if r else None


def has_active_form(update: Update) -> bool:
    """Is this text message (in a private chat) an answer to a form? Cheap: one indexed-free lookup on private chats only."""
    chat = update.effective_chat
    if chat is None or chat.type != "private" or update.effective_user is None:
        return False
    return _active_link_of(update.effective_user.id) is not None


async def handle_text_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    link = _active_link_of(update.effective_user.id)
    if link is None:
        return
    if not link.get("lang"):
        await _ask_language(context.bot, update.effective_chat.id, link)
        return
    lang = link["lang"]
    q = _next_question(link)
    if q is None:
        await _finish(context.bot, update.effective_chat.id, link, update.effective_user)
        return
    text = (update.message.text or "").strip()
    if q["choices"]:
        _shown_text, buttons = await localized(link, lang, q)
        wanted = text.lower()
        index = next((i for i, c in enumerate(q["choices"]) if c.lower() == wanted or (buttons and buttons[i].lower() == wanted)), None)
        if index is None:
            await update.message.reply_text(tr(lang, "tap_button"))
            await _ask(context.bot, update.effective_chat.id, link, q)
            return
        text = q["choices"][index]                       # always the ORIGINAL choice
    if not text:
        await update.message.reply_text(tr(lang, "type_please"))
        return
    if len(text) > MAX_ANSWER_LEN:
        await update.message.reply_text(tr(lang, "too_long", limit=MAX_ANSWER_LEN))
        return
    await _record(context.bot, update.effective_chat.id, link, q, text, update.effective_user)


async def choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A tap on one of a question's buttons: jfc_<token>_<index>."""
    query = update.callback_query
    await query.answer()
    m = re.match(rf"^{CALLBACK_PREFIX}([A-Za-z0-9_-]+)_(\d+)$", query.data or "")
    link = _link(m.group(1)) if m else None
    if not link or link["status"] != "filling" or link["user_id"] != str(query.from_user.id):
        return
    q = _next_question(link)
    idx = int(m.group(2))
    if q is None or not q["choices"] or idx >= len(q["choices"]):
        return                                            # an old button of a question that is already answered
    answer = q["choices"][idx]                            # the ORIGINAL choice is what is stored
    _shown_text, buttons = await localized(link, link.get("lang") or DEFAULT_LANG, q)
    shown = buttons[idx] if buttons and idx < len(buttons) else answer
    try:
        await query.edit_message_text(f"{query.message.text}\n\n✅ {shown}")
    except Exception:
        pass
    await _record(context.bot, query.message.chat_id, link, q, answer, query.from_user)


async def _record(bot, chat_id, link, q: dict, answer: str, user) -> None:
    with get_connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO join_form_responses (token, question_id, question_text, answer, submitted_at) VALUES (?, ?, ?, ?, ?)",
            (link["token"], q["id"], q["question"], answer, now2ddmmyy()),
        )
        conn.commit()
    nxt = _next_question(link)
    if nxt is None:
        await _finish(bot, chat_id, link, user)
    else:
        await _ask(bot, chat_id, link, nxt)


async def _finish(bot, chat_id, link, user) -> None:
    """All answered: keep them, then send the one-time invitation (retried by opening the link again if it fails)."""
    lang = link.get("lang") or guess_lang(user)
    first_time = link["status"] == "filling"
    if first_time:
        _set_link(link["token"], status="answered", answered_at=now2ddmmyy())
        asyncio.ensure_future(_write_sheet_row(link, user))
    if not link["target"]:                       # a pass through a SHARED link: the answers are all there is
        _set_link(link["token"], status="done")
        await bot.send_message(chat_id=chat_id, text=tr(lang, "saved_only"))
        return
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=int(link["target"]), member_limit=1,
            expire_date=datetime.now() + timedelta(hours=INVITE_TTL_HOURS), name=f"form {link['token'][:8]}")
    except Exception as e:
        logger.error(f"Join form {link['token']}: could not create the invitation to {link['target']}: {e}")
        await bot.send_message(chat_id=chat_id, text=tr(lang, "saved_failed"))
        if link["created_by"]:
            try:
                await bot.send_message(chat_id=int(link["created_by"]), text=(
                    f"{ICON_WARNING} Someone finished the join form but I could not create the invitation to {link['target']}: {e}\n"
                    f"Check that I am an admin there with the 'Invite users' right. The person can open their link again to retry."))
            except Exception:
                pass
        return
    _set_link(link["token"], status="done")
    await bot.send_message(chat_id=chat_id, text=tr(lang, "saved_invite", days=INVITE_TTL_HOURS // 24, link=invite.invite_link))


async def _write_sheet_row(link, user) -> None:
    """The JoinForm tab of the hub's sheet (best effort - the answers are in SQLite either way)."""
    try:
        sheet_id = await get_sheet_for_chat(link["hub"])
        ss = await open_spreadsheet(sheet_id) if sheet_id else None
        if ss is None:
            return
        name = form_name(link["form_id"]) if link.get("form_id") is not None else DEFAULT_FORM
        tab = SHEET_TAB if name == DEFAULT_FORM else f"{SHEET_TAB}_{name}"
        try:
            ws = await ss.worksheet(tab)
        except WorksheetNotFound:
            ws = await ss.add_worksheet(title=tab, rows=1000, cols=12)
        answers = {text: ans for text, ans in _answers(link["token"]).values()}
        header = list(await ws.row_values(1))
        wanted = SHEET_BASE + header[len(SHEET_BASE):] if header[:len(SHEET_BASE)] == SHEET_BASE else list(SHEET_BASE)
        wanted += [t for t in answers if t not in wanted]
        if wanted != header:
            await ws.update("A1", [wanted])
        person = " ".join(x for x in (getattr(user, "first_name", None), getattr(user, "last_name", None)) if x)
        row = [now2ddmmyy(), str(user.id), getattr(user, "username", None) or "", person, link["target"]]
        await ws.append_row(row + [answers.get(h, "") for h in wanted[len(SHEET_BASE):]])
    except Exception as e:
        logger.error(f"Join form {link['token']}: the JoinForm tab was not written (the answers are in the database): {e}")
