"""M7h-lite (founder, 8 Dec): Settings → AI model is a list of models tried in order, Local (Qwen) always last.

Fake providers only: no real key, no network. Simulated 429s, quotas and timeouts walk the list in order.
"""

from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from loguru import logger

import app.api.ai_model as ai_api
import app.api.ai_models as list_api
from app.llm.ai_model import AIModelChoice, AIModelStore, SecretBox, build_provider, list_models
from app.llm.base import LLMError, LLMUnavailable, Message
from app.llm.costs import CostLedger
from app.llm.fake import FakeProvider
from app.llm.local_gate import OWNER_TURN
from app.llm.model_list import (
    COOL_S,
    MIGRATED_ID,
    ModelListData,
    ModelListStore,
    ModelPool,
    ModelRow,
    reset_seconds,
)
from app.llm.router import LLMRouter
from app.main import create_app
from tests.test_m7a_ai_model import KEY as CARD_KEY
from tests.test_m7a_ai_model import SECRET, Server
from tests.test_m7a_ai_model import secured as secured_fixture

secured = secured_fixture

# Fake keys shaped as each provider's (F139: the prefix picks the provider). Never real.
KEY = "gsk_FAKE-REALLYSECRET-9f3c"
KEYS = {"groq": KEY, "openai": "sk-FAKE-REALLYSECRET-9f3c"}


# --- fakes ------------------------------------------------------------------------------------------------------------
def cloud(name: str, model: str, script: list[Any] | None = None, text: str = "cloud answer") -> FakeProvider:
    provider = FakeProvider(script, name=name, model=model, is_cloud=True, text=text)
    return provider


def limited(after: float | None = None, detail: str = "rate limit reached") -> LLMUnavailable:
    return LLMUnavailable("429", status=429, detail=detail, retry_after=after)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def pool_router(rows: list[tuple[str, str, FakeProvider]], *, mode: str = "fallback", local: Any = None,
                clock: Clock | None = None) -> tuple[LLMRouter, ModelPool, FakeProvider]:  # fmt: skip
    local = local or FakeProvider(name="ollama", model="qwen3:8b", text="local answer")
    data = ModelListData(
        rows=[
            ModelRow(id=f"r{i}", preset=preset, model=model, key_token="x") for i, (preset, model, _) in enumerate(rows)
        ],
        mode=mode,  # type: ignore[arg-type]
    )
    providers: dict[str, Any] = {}
    for i, (_, _, provider) in enumerate(rows):
        provider.row_id = f"r{i}"  # type: ignore[attr-defined]
        providers[f"r{i}"] = provider
    pool = ModelPool(data, providers, clock=clock or Clock())
    router = LLMRouter(local, providers["r0"] if providers else None, cloud_allowed=True)
    router.pool = pool
    return router, pool, local


MSGS = [Message.user("hello")]


# --- item 4: rate limit, quota, timeout or error → the next row at once; that row cools ---------------------------
async def test_a_429_moves_to_the_next_row_at_once_and_the_row_cools_until_its_reset() -> None:
    clock = Clock()
    groq = cloud("groq", "llama-3.3-70b", [limited(after=42.0)])
    gemini = cloud("gemini", "gemini-3.8-flash", text="from gemini")
    router, pool, local = pool_router([("groq", "llama-3.3-70b", groq), ("gemini", "gemini-3.8-flash", gemini)],
                                      clock=clock)  # fmt: skip
    done = await router.complete("cloud", MSGS)
    assert done.text == "from gemini" and done.fallback_from == "groq" and local.calls == []
    assert pool.status(pool.rows[0]) == "cooling" and pool.states["r0"].cooling_until == clock.now + 42.0
    again = await router.complete("cloud", MSGS)  # the cooling row is skipped: no call against the limit
    assert again.text == "from gemini" and len(groq.calls) == 1
    clock.now += 43
    assert pool.status(pool.rows[0]) == "ready"  # back after its reset, silently
    assert (await router.complete("cloud", MSGS)).text == "cloud answer"


@pytest.mark.parametrize(
    "failure,kind",
    [
        (limited(detail='{"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota exceeded"}}'), "quota"),
        (TimeoutError(), "timeout"),
        (LLMUnavailable("read timeout", network=True, detail="ReadTimeout"), "timeout"),
        (LLMUnavailable("503", status=503, detail="overloaded"), "busy"),
        (LLMError("500", status=500, detail="boom"), "error"),
    ],
)
async def test_quota_timeout_and_provider_errors_walk_the_list_in_order(failure: BaseException, kind: str) -> None:
    clock = Clock()
    first = cloud("groq", "a", [failure])
    second = cloud("openrouter", "b", [limited()])
    third = cloud("gemini", "c", text="third")
    router, pool, local = pool_router([("groq", "a", first), ("openrouter", "b", second), ("gemini", "c", third)],
                                      clock=clock)  # fmt: skip
    done = await router.complete("cloud", MSGS)
    assert done.text == "third" and [len(first.calls), len(second.calls), len(third.calls)] == [1, 1, 1]
    assert pool.states["r0"].reason == kind and pool.states["r0"].cooling_until == clock.now + COOL_S  # ~60 s
    assert pool.status(pool.rows[1]) == "cooling" and local.calls == []


async def test_local_is_the_last_resort_when_every_row_fails() -> None:
    a, b = cloud("groq", "a", [limited()]), cloud("gemini", "b", [TimeoutError()])
    router, _pool, local = pool_router([("groq", "a", a), ("gemini", "b", b)])
    done = await router.complete("cloud", MSGS)
    assert done.text == "local answer" and done.provider == "ollama"
    assert router.chain("cloud") == [local]  # both cooling: only Local now


async def test_a_refused_key_stops_its_row_until_it_is_switched_on_again() -> None:
    a = cloud("groq", "a", [LLMUnavailable("401", status=401, detail="invalid api key")])
    router, pool, _local = pool_router([("groq", "a", a), ("gemini", "b", cloud("gemini", "b"))])
    await router.complete("cloud", MSGS)
    assert pool.status(pool.rows[0]) == "failed" and pool.states["r0"].failed == "Key failed: the key was refused"


def test_reset_hints_are_read_in_seconds() -> None:
    assert reset_seconds("12") == 12.0
    assert reset_seconds("7.66s") == pytest.approx(7.66)
    assert reset_seconds("2m59.56s") == pytest.approx(179.56)
    assert reset_seconds("1h2m") == 3720.0
    assert reset_seconds("250ms") == 0.25
    assert reset_seconds("soon") is None


def test_the_provider_error_carries_the_reset_hint() -> None:
    import httpx

    from app.llm.cloud import _http_error

    response = httpx.Response(429, headers={"retry-after": "17"}, request=httpx.Request("POST", "https://x"))
    exc = _http_error("Groq", httpx.HTTPStatusError("429", request=response.request, response=response))
    assert exc.status == 429 and exc.retry_after == 17.0


# --- item 3: Local last; "Local only"; "Share the load" -------------------------------------------------------------
def test_local_only_turns_every_cloud_row_off() -> None:
    router, pool, local = pool_router([("groq", "a", cloud("groq", "a")), ("gemini", "b", cloud("gemini", "b"))])
    assert [p.name for p in router.chain("cloud")] == ["groq", "gemini", "ollama"]  # Local always last
    pool.local_only = True
    assert router.chain("cloud") == [local]
    assert {pool.status(r) for r in pool.rows} == {"off"}


def test_share_the_load_rotates_rows_of_the_same_provider_and_model_then_falls_back_in_order() -> None:
    k1, k2 = cloud("groq", "llama"), cloud("groq", "llama")
    gem = cloud("gemini", "flash")
    router, _pool, local = pool_router(
        [("groq", "llama", k1), ("groq", "llama", k2), ("gemini", "flash", gem)], mode="share"
    )
    firsts = [router.chain("cloud")[0] for _ in range(4)]
    assert firsts == [k1, k2, k1, k2]
    assert router.chain("cloud")[1:] in ([k1, gem, local], [k2, gem, local])
    router.pool.mode = "fallback"  # type: ignore[union-attr]
    assert [router.chain("cloud")[0] for _ in range(3)] == [k1, k1, k1]


# --- item 8: privacy, prices ------------------------------------------------------------------------------------------
def test_privacy_skips_the_cloud_rows_and_the_cap_skips_a_row(tmp_path: Path) -> None:
    a, b = cloud("groq", "priced"), cloud("gemini", "unpriced")
    router, _pool, local = pool_router([("groq", "priced", a), ("gemini", "unpriced", b)])
    assert router.chain("local", agent_type="financial_analyst") == [local]  # a local agent never sees a cloud row
    router.ledger = CostLedger(tmp_path / "calls.jsonl", prices={"priced": (1.0, 1.0)})
    assert router.chain("cloud") == [a, local]  # a row with no known price is never called


# --- item 9: the owner's turn goes first on Local --------------------------------------------------------------------
async def test_an_owner_turn_goes_first_on_the_local_model_while_agents_use_it() -> None:
    order: list[str] = []
    release = asyncio.Event()

    class Slow(FakeProvider):
        async def _complete(self, messages: Any, tools: Any, json_schema: Any) -> Any:
            who = messages[-1].content
            order.append(f"start {who}")
            if who == "owner":
                await release.wait()
            order.append(f"end {who}")
            return await super()._complete(messages, tools, json_schema)

    local = Slow(name="ollama", model="qwen3:8b")
    router = LLMRouter(local)

    async def owner() -> None:
        token = OWNER_TURN.set(True)
        try:
            await router.local_call(local, [Message.user("owner")])
        finally:
            OWNER_TURN.reset(token)

    owner_task = asyncio.create_task(owner())
    await asyncio.sleep(0)
    agent_task = asyncio.create_task(router.complete("local", [Message.user("agent")]))
    await asyncio.sleep(0.05)
    assert order == ["start owner"]  # the agent waits while the owner's turn is understood
    release.set()
    await asyncio.gather(owner_task, agent_task)
    assert order == ["start owner", "end owner", "start agent", "end agent"]


# --- item 1, 2, 4, 8: the API ---------------------------------------------------------------------------------------
@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, secured: Any) -> Any:
    import httpx

    srv = Server()
    transport = httpx.MockTransport(srv.handle)

    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.llm.ai_model._sleep", instant)
    monkeypatch.setattr(ai_api, "build_provider", functools.partial(build_provider, transport=transport))
    monkeypatch.setattr(list_api, "list_models", functools.partial(list_models, transport=transport))
    monkeypatch.setattr(ai_api, "internet_works", functools.partial(ai_api.internet_works, transport=transport))
    with TestClient(create_app(secured)) as client:
        yield client, srv, secured


def test_no_keys_means_local_only_with_local_as_the_only_row(api: Any) -> None:
    client, _srv, _settings = api
    view = client.get("/api/settings/ai-models").json()
    assert view["rows"] == [] and view["local_only"] is True and view["mode"] == "fallback"
    assert view["local"]["provider"] == "Local" and view["local"]["title"] == "Qwen on our server"
    labels = [p["label"] for p in view["providers"]]
    assert labels == ["Groq", "Gemini", "OpenRouter", "OpenAI", "Anthropic", "Other OpenAI-compatible"]


def test_add_tests_the_key_and_keeps_only_a_valid_one(api: Any) -> None:
    import httpx

    client, srv, settings = api
    srv.reply = lambda request: httpx.Response(401, json={"error": {"message": "Invalid API key"}})
    bad = client.post("/api/settings/ai-models/add", json={"preset": "groq", "api_key": KEY}).json()
    assert bad["ok"] is False and bad["message"].startswith("Wrong key") and bad["view"]["rows"] == []
    assert not (settings.workspace_data_dir() / "ai_models.json").exists()


def test_rows_are_added_one_at_a_time_the_same_provider_twice_keys_masked_and_encrypted(api: Any) -> None:
    client, _srv, settings = api
    captured: list[str] = []
    sink = logger.add(lambda m: captured.append(str(m)), level="DEBUG")
    try:
        first = client.post("/api/settings/ai-models/add", json={"preset": "groq", "api_key": KEY}).json()
        other = KEY[:-4] + "abcd"
        second = client.post("/api/settings/ai-models/add", json={"preset": "groq", "api_key": other}).json()
    finally:
        logger.remove(sink)
    assert first["ok"] and second["ok"], (first["message"], second["message"])
    rows = second["view"]["rows"]
    assert [r["provider"] for r in rows] == ["Groq", "Groq"]
    assert [r["key"] for r in rows] == ["•••f3c", "•••bcd"] and {r["status_text"] for r in rows} == {"Ready"}
    stored = (settings.workspace_data_dir() / "ai_models.json").read_text(encoding="utf-8")
    body = json.dumps([first, second])
    for leak in (KEY, other, KEY[-8:]):
        assert leak not in stored and leak not in body and not any(leak in line for line in captured)
    token = json.loads(stored)["rows"][0]["key_token"]
    assert SecretBox(SECRET).decrypt(token) == KEY  # Fernet under the server secret
    router = client.app.state.orchestrator.router
    assert router.cloud_allowed and [p.is_cloud for p in router.chain("cloud")] == [True, True, False]


def test_reorder_by_ids_switch_off_and_delete_local_stays_last(api: Any) -> None:
    client, _srv, _settings = api
    for preset in ("groq", "openai"):
        client.post("/api/settings/ai-models/add", json={"preset": preset, "api_key": KEYS[preset]})
    view = client.get("/api/settings/ai-models").json()
    ids = [r["id"] for r in view["rows"]]
    moved = client.post("/api/settings/ai-models/order", json={"ids": ids[::-1]}).json()
    assert [r["provider"] for r in moved["rows"]] == ["OpenAI", "Groq"]
    router = client.app.state.orchestrator.router
    assert [p.name for p in router.chain("cloud")] == ["openai", "groq", router.local.name]
    assert client.post("/api/settings/ai-models/order", json={"ids": [ids[0]]}).status_code == 422
    off = client.patch(f"/api/settings/ai-models/rows/{ids[1]}", json={"enabled": False}).json()
    assert [r["status_text"] for r in off["rows"]] == ["Off", "Ready"]
    assert [p.name for p in router.chain("cloud")] == ["groq", router.local.name]
    gone = client.delete(f"/api/settings/ai-models/rows/{ids[0]}").json()
    assert [r["provider"] for r in gone["rows"]] == ["OpenAI"]
    assert client.delete("/api/settings/ai-models/rows/local").status_code == 404  # Local cannot be deleted


def test_local_only_and_share_the_load_options(api: Any) -> None:
    client, _srv, _settings = api
    client.post("/api/settings/ai-models/add", json={"preset": "groq", "api_key": KEY})
    view = client.post("/api/settings/ai-models/options", json={"local_only": True, "mode": "share"}).json()
    assert view["local_only"] is True and view["mode"] == "share" and view["rows"][0]["status_text"] == "Off"
    router = client.app.state.orchestrator.router
    assert router.chain("cloud") == [router.local]


def test_a_cooling_row_shows_cooling_until_hh_mm(api: Any) -> None:
    client, _srv, _settings = api
    client.post("/api/settings/ai-models/add", json={"preset": "groq", "api_key": KEY})
    router = client.app.state.orchestrator.router
    provider = router.chain("cloud")[0]
    router.pool.failed(provider, limited(after=120))
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    # Fix round 8 (F154): a rate-limited row reads "Rate limited · back at hh:mm"
    assert row["status"] == "cooling" and row["status_text"].startswith("Rate limited · back at ")
    assert len(row["status_text"].removeprefix("Rate limited · back at ")) == 5  # hh:mm


def test_an_existing_single_key_migrates_to_row_1(secured: Any) -> None:
    box = SecretBox(SECRET)
    AIModelStore(secured.workspace_data_dir()).save(
        AIModelChoice(
            active=True,
            preset="gemini",
            model="gemini-3.8-flash",
            key_token=box.encrypt(CARD_KEY),
            key_last4="••••9f3c",
        )
    )
    with TestClient(create_app(secured)) as client:
        client.put("/api/settings", json={"cloud_allowed": True})  # as the M7a card left it
        view = client.get("/api/settings/ai-models").json()
        assert [(r["id"], r["provider"], r["model"], r["key"]) for r in view["rows"]] == [
            (MIGRATED_ID, "Gemini", "gemini-3.8-flash", "•••f3c")
        ]
        router = client.app.state.orchestrator.router
        assert router.pool is not None and [p.name for p in router.chain("cloud")] == ["gemini", router.local.name]


def test_store_reads_a_damaged_file_as_local_only(tmp_path: Path) -> None:
    (tmp_path / "ai_models.json").write_text("{not json", encoding="utf-8")
    assert ModelListStore(tmp_path).load().rows == []
