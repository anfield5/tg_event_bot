"""translator.py: the Gemini API client (key, model in bot_settings, model list, translation shape checks). No real network."""
import json
import sys
from unittest.mock import AsyncMock, patch

import httpx
import pytest

sys.path.insert(0, ".")
import translator
from translator import TranslatorError

KEY = "SECRET-KEY-123"


@pytest.fixture(autouse=True)
def _key(monkeypatch, db_path):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)


def serve(monkeypatch, handler):
    """Every httpx.AsyncClient in translator talks to `handler` instead of the network."""
    real = httpx.AsyncClient
    monkeypatch.setattr(translator.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def answer(text):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


class TestModelSetting:
    def test_default_until_an_owner_chooses(self, db_path):
        assert translator.get_model() == translator.DEFAULT_MODEL
        assert translator.get_model_info() == {"model": translator.DEFAULT_MODEL, "is_default": True, "set_by": None, "set_at": None}

    def test_the_choice_is_stored_in_bot_settings_with_who_and_when(self, db_path):
        translator.set_model("gemini-9-pro", 555)
        assert translator.get_model() == "gemini-9-pro"
        info = translator.get_model_info()
        assert info["model"] == "gemini-9-pro" and not info["is_default"] and info["set_by"] == "555" and info["set_at"]
        import sqlite3
        row = sqlite3.connect(db_path).execute("SELECT scope, key, value FROM bot_settings WHERE key = 'gemini.model'").fetchone()
        assert row == ("*", "gemini.model", "gemini-9-pro")


class TestRequests:
    async def test_without_a_key_nothing_is_sent(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "")
        assert not translator.is_configured()
        with pytest.raises(TranslatorError, match="GEMINI_API_KEY"):
            await translator.translate_texts(["Hi"], "en", "uk")

    async def test_the_key_travels_in_a_header_never_in_the_url(self, monkeypatch, db_path):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, json=answer('["Привіт"]'))
        serve(monkeypatch, handler)
        await translator.translate_texts(["Hi"], "en", "uk")
        assert seen[0].headers["x-goog-api-key"] == KEY
        assert KEY not in str(seen[0].url)

    async def test_the_model_in_the_url_is_the_one_from_the_database(self, monkeypatch, db_path):
        translator.set_model("gemini-chosen", 1)
        urls = []

        def handler(request):
            urls.append(request.url.path)
            return httpx.Response(200, json=answer('["Привіт"]'))
        serve(monkeypatch, handler)
        await translator.translate_texts(["Hi"], "en", "uk")
        assert urls == ["/v1beta/models/gemini-chosen:generateContent"]

    async def test_an_error_answer_is_reported_without_the_key(self, monkeypatch):
        serve(monkeypatch, lambda r: httpx.Response(403, json={"error": {"message": "API key not valid"}}))
        with pytest.raises(TranslatorError) as e:
            await translator.translate_texts(["Hi"], "en", "uk")
        assert "403" in str(e.value) and KEY not in str(e.value)

    async def test_a_network_failure_becomes_a_translator_error(self, monkeypatch):
        def handler(request):
            raise httpx.ConnectError("boom", request=request)
        serve(monkeypatch, handler)
        with pytest.raises(TranslatorError, match="network"):
            await translator.translate_texts(["Hi"], "en", "uk")


class TestListModels:
    def _page(self, *ids):
        return [{"name": f"models/{i}", "supportedGenerationMethods": ["generateContent"]} for i in ids]

    async def test_only_the_newest_stable_flash_and_flash_lite_models_are_offered(self, monkeypatch):
        pages = {
            None: {"models": self._page(
                "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.5-pro", "gemini-3.1-pro-preview", "gemini-3.5-flash-preview-09-2026",
                "gemini-2.5-flash-preview-tts", "gemini-2.0-flash-exp", "gemini-2.0-flash-001", "gemini-flash-latest", "text-bison",
                "gemini-3.5-flash-live", "gemini-3.5-flash-image") + [
                {"name": "models/gemini-embedding-001", "supportedGenerationMethods": ["embedContent"]}], "nextPageToken": "p2"},
            "p2": {"models": self._page("gemini-3.1-flash", "gemini-3.0-flash", "gemini-2.5-flash", "gemini-2.0-flash",
                                        "gemini-3.1-flash-lite", "gemini-2.5-flash-lite")},
        }
        serve(monkeypatch, lambda r: httpx.Response(200, json=pages[r.url.params.get("pageToken")]))
        # Flash: 3.5, 3.1, 3.0 (2.5 and 2.0 are older than the newest three); Flash-Lite: 3.5, 3.1, 2.5. Newest first, Flash before Flash-Lite.
        assert [m["id"] for m in await translator.list_models()] == [
            "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash", "gemini-3.1-flash-lite", "gemini-3.0-flash", "gemini-2.5-flash-lite"]

    async def test_a_model_that_cannot_generate_text_is_not_offered(self, monkeypatch):
        serve(monkeypatch, lambda r: httpx.Response(200, json={"models": [
            {"name": "models/gemini-3.5-flash", "supportedGenerationMethods": ["embedContent"]}]}))
        assert await translator.list_models() == []

    def test_preview_and_experimental_names_are_unstable(self):
        for bad in ("gemini-3.5-flash-preview", "gemini-2.0-flash-exp", "gemini-3.1-PRO-Preview"):
            assert not translator.is_stable(bad)
        for good in ("gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-2.5-pro"):
            assert translator.is_stable(good)


class TestTranslationShape:
    async def _say(self, monkeypatch, text, texts=("Name?", "Yes")):
        serve(monkeypatch, lambda r: httpx.Response(200, json=answer(text)))
        return await translator.translate_texts(list(texts), "en", "es")

    async def test_a_good_answer_comes_back_in_order(self, monkeypatch, db_path):
        assert await self._say(monkeypatch, '["¿Cómo te llamas?", "Sí"]') == ["¿Cómo te llamas?", "Sí"]

    @pytest.mark.parametrize("bad", ['["only one"]', "not json", '{"a": 1}', '["a", ""]', '["a", 5]', json.dumps(["a", "x" * 500])])
    async def test_an_answer_of_the_wrong_shape_is_refused(self, monkeypatch, db_path, bad):
        with pytest.raises(TranslatorError):
            await self._say(monkeypatch, bad)

    async def test_the_same_language_or_an_unknown_one_needs_no_request(self, monkeypatch):
        assert await translator.translate_texts(["Hi"], "en", "en") == ["Hi"]
        with pytest.raises(TranslatorError):
            await translator.translate_texts(["Hi"], "en", "fr")

    async def test_the_prompt_asks_for_a_friendly_tone_between_the_right_languages(self, monkeypatch, db_path):
        bodies = []

        def handler(request):
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=answer('["Привіт"]'))
        serve(monkeypatch, handler)
        await translator.translate_texts(["Hi"], "en", "uk")
        prompt = bodies[0]["contents"][0]["parts"][0]["text"]
        assert "English to Ukrainian" in prompt and "friendly" in prompt
        assert bodies[0]["generationConfig"]["responseMimeType"] == "application/json"

    async def test_a_blocked_answer_without_text_is_an_error(self, monkeypatch, db_path):
        serve(monkeypatch, lambda r: httpx.Response(200, json={"candidates": [{"finishReason": "SAFETY"}]}))
        with pytest.raises(TranslatorError, match="no text"):
            await translator.translate_texts(["Hi"], "en", "uk")
