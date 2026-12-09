"""Fix round 6 on PR #22 (founder test, 9 Dec): F143, F144, F146-F149 and F120 again. Fake providers only, no real key.

Each test failed on a6f65ef (the head before this round) and passes now; see HANDOVER "Fix round 6".
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from loguru import logger

from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_m7h_lite import api as api_fixture

secured = secured_fixture
api = api_fixture

GROQ_KEY = "gsk_FAKE-not-a-real-key-ROUND6-77aa"  # never real
GROQ_KEY_2 = "gsk_FAKE-not-a-real-key-ROUND6-88bb"
RETIRED = ("llama-3.3-70b-versatile", "llama-3.1-8b-instant")  # Groq retired both (founder, 9 Dec)


def groq_models(*current: str) -> dict[str, Any]:
    """A fake Groq models endpoint: two retired models still listed, non-chat models, a preview, and `current`."""
    return {
        "data": [
            {"id": "llama-3.3-70b-versatile", "active": True},
            {"id": "llama-3.1-8b-instant", "active": True},
            {"id": "nomic-embed-text-v2", "active": True},
            {"id": "whisper-large-v4", "active": True},
            {"id": "meta-llama/llama-guard-5-12b", "active": True},
            {"id": "playai-tts-2", "active": True},
            {"id": "qwen/qwen4-32b-preview", "active": True},
            *({"id": model, "active": True} for model in current),
        ]
    }


class Groq:
    """What the fake Groq answers: its live list, and which models still answer a chat call."""

    def __init__(self, *current: str) -> None:
        self.current = list(current)
        self.chats: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=groq_models(*self.current))
        model = json.loads(request.content)["model"]
        self.chats.append(model)
        if model in RETIRED or model not in [*self.current, "qwen/qwen4-32b-preview"]:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": f"The model `{model}` has been decommissioned and is no longer supported.",
                        "type": "invalid_request_error",
                        "code": "model_decommissioned",
                    }
                },
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})


def _add(client: Any, key: str = GROQ_KEY, preset: str = "groq", model: str = "") -> dict[str, Any]:
    return client.post("/api/settings/ai-models/add", json={"preset": preset, "model": model, "api_key": key}).json()


# --- F143: the model comes from the provider's live list, never a hard-coded name -------------------------------------
def test_f143_add_picks_a_current_chat_model_from_the_live_list(api: Any) -> None:
    """9 Dec: Groq retired llama-3.3-70b-versatile (our configured default) and llama-3.1-8b-instant."""
    client, srv, settings = api
    groq = Groq("moonshotai/kimi-k3")
    srv.reply = groq
    got = _add(client)
    assert got["ok"] is True, got["message"]
    row = got["view"]["rows"][0]
    assert row["model"] == "moonshotai/kimi-k3" and row["status_text"] == "Ready"
    assert settings.groq_model not in (row["model"],)
    # skipped by rule: embedding, audio, guard and preview models are never auto-picked, nor tried
    assert not any(m in groq.chats for m in ("nomic-embed-text-v2", "whisper-large-v4", "qwen/qwen4-32b-preview"))
    # the row's dropdown is the live list (chat models only), the picked one first
    assert row["models"][0] == "moonshotai/kimi-k3"
    assert "qwen/qwen4-32b-preview" in row["models"] and "nomic-embed-text-v2" not in row["models"]
    assert "whisper-large-v4" not in row["models"] and "meta-llama/llama-guard-5-12b" not in row["models"]


def test_f143_the_add_row_offers_no_configured_model_names(api: Any) -> None:
    client, _srv, settings = api
    view = client.get("/api/settings/ai-models").json()
    groq = next(p for p in view["providers"] if p["id"] == "groq")
    assert groq["models"] == [] and settings.groq_model not in groq["models"]


def test_f143_a_busy_provider_never_saves_a_configured_model_name(api: Any) -> None:
    client, srv, settings = api
    srv.reply = lambda request: httpx.Response(503, json={"error": {"message": "over capacity"}})
    got = _add(client)
    assert got["ok"] is True and got["code"] == "pending", got["message"]
    assert got["view"]["rows"][0]["model"] == "" and settings.groq_model not in got["message"]


def test_f143_the_row_dropdown_changes_the_model_only_to_one_from_the_live_list(api: Any) -> None:
    client, srv, _settings = api
    srv.reply = Groq("moonshotai/kimi-k3", "openai/gpt-oss-120b")
    row = _add(client)["view"]["rows"][0]
    assert row["model"] == "openai/gpt-oss-120b"
    view = client.patch(f"/api/settings/ai-models/rows/{row['id']}", json={"model": "moonshotai/kimi-k3"}).json()
    assert view["rows"][0]["model"] == "moonshotai/kimi-k3"
    assert client.app.state.orchestrator.router.chain("cloud")[0].model == "moonshotai/kimi-k3"
    refused = client.patch(f"/api/settings/ai-models/rows/{row['id']}", json={"model": "made-up-model"})
    assert refused.status_code == 422


async def test_f143_model_not_found_on_a_stored_row_repicks_quietly_and_never_fails_the_key(api: Any) -> None:
    from app.llm.base import Message

    client, srv, _settings = api
    groq = Groq("openai/gpt-oss-120b")
    srv.reply = groq
    _add(client)
    groq.current = ["openai/gpt-oss-140b"]  # Groq retires gpt-oss-120b after the key was added
    router = client.app.state.orchestrator.router
    import app.api.ai_model as ai_api  # its build_provider is the fake-transport one (the fixture)

    for rid in list(router.pool.providers):  # the pool's providers on the fake transport too
        provider = ai_api.build_provider(ai_api.preset_for("groq"), "openai/gpt-oss-120b", GROQ_KEY)
        provider.row_id = rid
        router.pool.providers[rid] = provider
    await router.complete("cloud", [Message.user("hello")])  # Groq: "decommissioned"; Local answers this call
    await asyncio.gather(*client.app.state.model_repicks.values())
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["model"] == "openai/gpt-oss-140b", row
    assert row["status"] == "ready" and not row["status_text"].startswith("Key failed")
    assert row["note"] == "Groq no longer offers openai/gpt-oss-120b, so this row now uses openai/gpt-oss-140b."


def test_f143_model_gone_is_its_own_kind_never_a_key_failure() -> None:
    from app.llm.base import LLMError
    from app.llm.model_list import classify

    decommissioned = LLMError("400", status=400, detail="The model `llama-3.3-70b-versatile` has been decommissioned")
    gemini_404 = LLMError("404", status=404, detail="models/gemini-2.5-flash is not found for API version v1beta")
    assert classify(decommissioned)[0] == "model" and classify(gemini_404)[0] == "model"
    assert classify(LLMError("401", status=401, detail="invalid api key"))[0] == "key"


# --- F144: the same key twice ----------------------------------------------------------------------------------------
def test_f144_a_key_already_in_the_list_is_not_added_again_and_never_shown(api: Any) -> None:
    client, srv, _settings = api
    srv.reply = Groq("openai/gpt-oss-120b")
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    try:
        assert _add(client)["ok"] is True
        assert _add(client, GROQ_KEY_2)["ok"] is True
        posts = len(srv.posts)
        again = _add(client, GROQ_KEY_2)
        assert again["ok"] is False and again["message"] == "This key is already in your list (row 2)."
        assert len(again["view"]["rows"]) == 2 and len(srv.posts) == posts  # nothing added, nothing sent
        under_other = _add(client, f"  {GROQ_KEY}  ", preset="openai")
        assert under_other["message"] == "This key is already in your list (row 1)."
    finally:
        logger.remove(sink)
    assert not any(GROQ_KEY in line or GROQ_KEY_2 in line for line in lines)
    assert GROQ_KEY not in json.dumps(again) and GROQ_KEY_2 not in json.dumps(again)
    saved = (_settings.workspace_data_dir() / "ai_models.json").read_text(encoding="utf-8")
    assert GROQ_KEY not in saved and all(len(r["key_hash"]) == 64 for r in json.loads(saved)["rows"])


def test_f144_a_row_saved_before_the_hash_still_counts(api: Any) -> None:
    from app.llm.model_list import ModelListStore

    client, srv, settings = api
    srv.reply = Groq("openai/gpt-oss-120b")
    _add(client)
    store = ModelListStore(settings.workspace_data_dir())
    data = store.load()
    data.rows[0].key_hash = ""  # as rows added before fix round 6
    store.save(data)
    assert _add(client)["message"] == "This key is already in your list (row 1)."
