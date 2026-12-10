"""
Machine translation through Google's Gemini API - used by the join form so a person can read the questions in their own
language (uk / en / es).

  * The API key is the environment variable GEMINI_API_KEY (never stored in the database, never logged; it travels in the
    x-goog-api-key header, not in the URL, so it cannot leak through request logs).
  * The MODEL is a global setting in the `bot_settings` table (scope `*`, key `gemini.model`) - the same place as the other
    bot-wide switches, which also records who changed it and when. Owners change it with /geminimodel; until they do,
    DEFAULT_MODEL is used.
  * Translation is best effort: every failure raises TranslatorError, and the callers fall back to the original text.
"""
import json
import os
import re

import httpx

from db import GLOBAL_SCOPE, get_setting, set_setting

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
MODEL_KEY = "gemini.model"
DEFAULT_MODEL = "gemini-3.5-flash-lite"      # Google describes it as the cheap model for translation; the owners may pick another with /geminimodel
TIMEOUT = 20.0
MAX_TRANSLATED_LEN = 400          # a translation longer than this is refused (the original is shown instead)
LANGUAGE_NAMES = {"uk": "Ukrainian", "en": "English", "es": "Spanish"}
# The model list offered to owners. The API does not say which models have a free tier, so this is a RULE, not a lookup:
# only the cheap, free-tier families - Flash and Flash-Lite - and only their plain stable ids (gemini-3.5-flash). That leaves out
# by itself every Pro model, every preview / experimental build, dated snapshots (-001, -0827), "-latest" aliases, and the
# embedding / speech / image / live variants. A model without a free quota answers the test request in /geminimodel with an
# error, so it is never saved. Only the newest versions of each family are shown.
_LISTABLE = re.compile(r"^gemini-(\d+(?:\.\d+)?)-(flash-lite|flash)$")
VERSIONS_SHOWN_PER_FAMILY = 3
_UNSTABLE = ("preview", "exp")                 # never accepted, not even when typed by name


class TranslatorError(Exception):
    """Anything that stops a translation: no key, no network, a refused request, an answer that is not what was asked for."""


def api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def is_configured() -> bool:
    return bool(api_key())


def get_model() -> str:
    """The model in use: the owners' choice from bot_settings, else DEFAULT_MODEL."""
    return get_setting(GLOBAL_SCOPE, MODEL_KEY) or DEFAULT_MODEL


def get_model_info() -> dict:
    """{model, is_default, set_by, set_at} - who chose the model and when (None for the default)."""
    from db import get_connection
    with get_connection() as conn:
        row = conn.execute("SELECT value, set_by, set_at FROM bot_settings WHERE scope = ? AND key = ?", (GLOBAL_SCOPE, MODEL_KEY)).fetchone()
    if not row or not row[0]:
        return {"model": DEFAULT_MODEL, "is_default": True, "set_by": None, "set_at": None}
    return {"model": row[0], "is_default": False, "set_by": row[1], "set_at": row[2]}


def set_model(model: str, by_user_id=None) -> None:
    set_setting(GLOBAL_SCOPE, MODEL_KEY, model, by_user_id)


async def _request(method: str, path: str, *, params=None, body=None) -> dict:
    """One call to the Gemini API -> the parsed JSON. Raises TranslatorError with a message that never contains the key."""
    key = api_key()
    if not key:
        raise TranslatorError("GEMINI_API_KEY is not set")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.request(method, API_ROOT + path, params=params, json=body, headers={"x-goog-api-key": key})
    except httpx.HTTPError as e:
        raise TranslatorError(f"network error: {type(e).__name__}") from None
    if response.status_code != 200:
        detail = ""
        try:
            detail = response.json().get("error", {}).get("message", "")
        except Exception:
            pass
        raise TranslatorError(f"Gemini answered {response.status_code}: {detail[:200]}".strip())
    try:
        return response.json()
    except ValueError:
        raise TranslatorError("Gemini sent something that is not JSON") from None


def is_stable(model_id: str) -> bool:
    """False for preview / experimental builds: they change without notice and have stricter limits."""
    return not any(word in model_id.lower() for word in _UNSTABLE)


def _newest_free_families(ids: list) -> list:
    """Applies the rule above to a list of model ids -> [{"id": ...}], newest version first (Flash before Flash-Lite)."""
    by_family = {}
    for model_id in set(ids):
        m = _LISTABLE.match(model_id)
        if m:
            by_family.setdefault(m.group(2), []).append((tuple(int(x) for x in m.group(1).split(".")), model_id))
    keep = []
    for family, versions in by_family.items():
        for version, model_id in sorted(versions, reverse=True)[:VERSIONS_SHOWN_PER_FAMILY]:
            keep.append((version, family == "flash", model_id))
    return [{"id": model_id} for _v, _f, model_id in sorted(keep, reverse=True)]


async def list_models() -> list:
    """The models to offer owners right now: [{"id": "gemini-3.5-flash"}], see _LISTABLE for what is (not) included."""
    found, token = [], None
    for _ in range(5):                                           # a few pages are plenty
        params = {"pageSize": 100}
        if token:
            params["pageToken"] = token
        data = await _request("GET", "/models", params=params)
        for m in data.get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                found.append(str(m.get("name", "")).removeprefix("models/"))
        token = data.get("nextPageToken")
        if not token:
            break
    return _newest_free_families(found)


async def check_model(model: str) -> None:
    """A tiny real request: raises TranslatorError if the model does not answer (so a broken choice is never saved)."""
    await _generate(model, "Reply with the single word: OK", max_tokens=8)


async def _generate(model: str, prompt: str, *, max_tokens: int = 1024, json_answer: bool = False) -> str:
    config = {"temperature": 0.3, "maxOutputTokens": max_tokens}
    if json_answer:
        config["responseMimeType"] = "application/json"
    data = await _request("POST", f"/models/{model}:generateContent", body={
        "contents": [{"parts": [{"text": prompt}]}], "generationConfig": config})
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise TranslatorError("Gemini returned no text (the answer may have been blocked)") from None


async def translate_texts(texts: list, src: str, dst: str) -> list:
    """Translates a list of short strings (a question and its button labels) in a friendly tone. Same length and order out as in."""
    if src == dst:
        return list(texts)
    if src not in LANGUAGE_NAMES or dst not in LANGUAGE_NAMES:
        raise TranslatorError("unsupported language")
    prompt = (
        f"You translate the questions of a sign-up form for a community chat from {LANGUAGE_NAMES[src]} to {LANGUAGE_NAMES[dst]}.\n"
        "Write the way a kind, polite organizer would talk to a new member: warm, natural and friendly, not word for word. "
        "Keep the meaning exactly - add nothing, drop nothing. Keep emoji and numbers. "
        "Items that are answer choices must stay short, like button labels.\n"
        f"The input is a JSON array of {len(texts)} strings. Reply with ONLY a JSON array of exactly {len(texts)} strings: "
        "the translations, in the same order.\n"
        f"Input: {json.dumps(list(texts), ensure_ascii=False)}"
    )
    answer = await _generate(get_model(), prompt, max_tokens=1024, json_answer=True)
    try:
        result = json.loads(answer)
    except ValueError:
        raise TranslatorError("the translation was not valid JSON") from None
    if (not isinstance(result, list) or len(result) != len(texts)
            or not all(isinstance(t, str) and t.strip() and len(t) <= MAX_TRANSLATED_LEN for t in result)):
        raise TranslatorError("the translation did not have the shape that was asked for")
    return [t.strip() for t in result]
