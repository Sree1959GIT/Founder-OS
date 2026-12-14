"""Fix round 5 on PR #22 (founder test on 9031bec, 8 Dec evening): F139-F142. Each test failed on 9031bec."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.conversation.intent import IntentRouter, TurnState, Understood, mend
from app.conversation.intent_eval import evaluate, fake_qwen, load
from app.conversation.manager import named_in
from app.llm.fake import FakeProvider
from tests.test_m7a_ai_model import ok_reply
from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_m7h_lite import api as api_fixture
from tests.test_meeting_golden import finance as finance_fixture
from tests.test_meeting_golden import golden

finance = finance_fixture
secured = secured_fixture
api = api_fixture
HOME = TurnState(place="home")
FOUNDER = [
    ("Can I start a Dubai office?", "start a Dubai office"),
    (
        "I have a few customers in Dubai who require support. So I want to start an office over there.",
        "start an office in Dubai",
    ),
]
NOT_WITH_YOU = "not quite with you"


# --- F141: a first statement of a decision on Home --------------------------------------------------------------------
@pytest.mark.parametrize(("text", "decision"), FOUNDER)
def test_f141a_the_mend_labels_a_first_decision_new_decision_with_its_words(text: str, decision: str) -> None:
    """8 Dec on Local: the model said confirm_intent with no decision; the floor asked "not quite with you" 6 times."""
    got = mend(Understood(action="confirm_intent"), text, HOME, named_in)
    assert (got.action, got.decision) == ("new_decision", decision)


def test_f141a_the_prompt_says_a_first_decision_is_new_decision() -> None:
    from app.conversation.intent import system_prompt

    prompt = system_prompt()
    assert "Can I start a Dubai office?" in prompt and "never empty for new_decision or confirm_intent" in prompt


def _unmended(manager: Any, said: dict[str, Any]) -> None:
    """The understanding step as the local model answered on 8 Dec, with no mend (the floor's own fallback)."""

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        return json.dumps({"reply": "", "confidence": 0.9, **said})

    provider = FakeProvider(default=answer)
    manager.router = IntentRouter(lambda: provider, timeout_s=2.0)  # no `find`: the mend does not run


@pytest.mark.parametrize(("text", "decision"), FOUNDER)
async def test_f141b_the_floor_takes_a_stated_decision_as_new_decision(finance: Any, text: str, decision: str) -> None:
    session, _wire, manager, _voices = golden(finance, "always")
    try:
        _unmended(manager, {"action": "confirm_intent"})
        outcome = await manager.turn(session.session_id, text)
        assert NOT_WITH_YOU not in outcome.reply, outcome.reply
        # B3 0.4: summed up in one line, the deeper look offered next; never "Is that right?"
        assert outcome.reply.startswith("Sounds like the real question is") and decision in outcome.reply, outcome.reply
        assert "Is that right?" not in outcome.reply
    finally:
        await session.close()


async def test_f141b_a_turn_with_no_decision_still_gets_asked(finance: Any) -> None:
    session, _wire, manager, _voices = golden(finance, "always")
    try:
        _unmended(manager, {"action": "confirm_intent"})
        outcome = await manager.turn(session.session_id, "Hmm, I'm not sure about that one.")
        assert NOT_WITH_YOU in outcome.reply
    finally:
        await session.close()


async def test_f141_intent_eval_shows_the_old_mistake_and_the_fix() -> None:
    rows = load()
    f141 = [r for r in rows if r.get("f141")]
    # B2b-fix item 2 (14 Dec): + 5 open decisions ("thinking of / considering / wondering about / exploring / not sure")
    assert len(f141) == 13 and {r["text"] for r in f141} >= {t for t, _ in FOUNDER}
    fake = fake_qwen(rows)
    old = await evaluate(IntentRouter(lambda: fake), rows)  # the model's answers as the floor takes them
    missed = {text for text, _want, got in old.misses if "no decision" in got}
    assert {r["text"] for r in f141} <= missed
    mended = await evaluate(IntentRouter(lambda: fake, find=named_in), rows)
    assert mended.correct == mended.total, mended.lines()


# --- F142: "Local only" only when the switch is on or no cloud row is usable ------------------------------------------
def _migrated(settings: Any, *, active: bool = True) -> None:
    from app.llm.ai_model import AIModelChoice, AIModelStore, SecretBox
    from tests.test_m7a_ai_model import KEY, SECRET

    AIModelStore(settings.workspace_data_dir()).save(
        AIModelChoice(
            active=active,
            preset="groq",
            model="llama-3.3-70b",
            key_token=SecretBox(SECRET).encrypt(KEY),
            key_last4="••••9f3c",
            verified_at="2026-12-08T10:00:00Z",
        )
    )


def _cloud(client: Any) -> dict[str, Any]:
    return next(d for d in client.get("/api/health").json()["dependencies"] if d["name"] == "cloud")


def test_f142_a_migrated_groq_key_is_in_use_not_local_only(secured: Any) -> None:
    """8 Dec: a Groq key (migrated to row 1), "Local only" never ticked, yet the header said "Local only" and Home
    "Private · Qwen on our server": they read the old card and the old "Allow cloud agents", not the list."""
    from fastapi.testclient import TestClient

    from app.main import create_app

    _migrated(secured)
    with TestClient(create_app(secured)) as client:  # "Allow cloud agents" was never saved on: cloud_allowed False
        info = _cloud(client)["info"]
        assert info["cloud_allowed"] is True and info["cloud_usable"] is True
        assert info["ai_model"]["text"] == "Groq · llama-3.3-70b"
        view = client.get("/api/settings/ai-models").json()
        assert view["local_only"] is False and view["rows"][0]["status_text"] == "Ready"
        router = client.app.state.orchestrator.router
        assert router.cloud_allowed and router.chain("cloud")[0].is_cloud


def test_f142_a_key_parked_on_qwen_comes_in_off_on_its_row_never_as_local_only(secured: Any) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app

    _migrated(secured, active=False)
    with TestClient(create_app(secured)) as client:
        view = client.get("/api/settings/ai-models").json()
        assert view["local_only"] is False and view["rows"][0]["status_text"] == "Off"


def test_f142_cooling_rows_name_the_model_in_use_and_local_only_follows_the_switch(secured: Any) -> None:
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.test_m7h_lite import limited

    _migrated(secured)
    with TestClient(create_app(secured)) as client:
        router = client.app.state.orchestrator.router
        router.pool.failed(router.chain("cloud")[0], limited(after=120))
        info = _cloud(client)["info"]
        assert info["cloud_allowed"] is True and info["cloud_usable"] is True  # not "Local only"
        assert info["ai_model"]["text"].startswith("Qwen for now · Groq back at ") and info["ai_model"]["cooling"]
        client.post("/api/settings/ai-models/options", json={"local_only": True})
        info = _cloud(client)["info"]
        assert info["cloud_allowed"] is False and info["ai_model"] is None  # the switch is on: Local only
        client.put("/api/settings", json={"cloud_allowed": True})  # "Allow cloud agents" is the same switch
        assert client.get("/api/settings/ai-models").json()["local_only"] is False
        client.put("/api/settings", json={"cloud_allowed": False})
        assert client.get("/api/settings/ai-models").json()["local_only"] is True


# --- F139: the key's prefix sets the provider -------------------------------------------------------------------------
GEMINI_KEY = "AIzaFAKE-not-a-real-key-000000009f3c"  # never real


def test_f139_a_gemini_key_pasted_under_groq_switches_to_gemini_and_is_added(api: Any) -> None:
    """8 Dec: a Gemini key with Provider = Groq was refused as a wrong key."""
    client, srv, _settings = api
    seen: list[str] = []

    def reply(request: Any) -> Any:
        seen.append(str(request.url))
        return ok_reply(request)

    srv.reply = reply
    got = client.post(
        "/api/settings/ai-models/add", json={"preset": "groq", "model": "llama-3.3-70b", "api_key": GEMINI_KEY}
    ).json()
    assert got["ok"] is True, got["message"]
    assert got["message"].startswith("This looks like a Gemini key, so I've switched to Gemini")
    assert got["view"]["rows"][0]["provider"] == "Gemini" and got["view"]["rows"][0]["model"].startswith("gemini")
    assert seen and all("generativelanguage" in url for url in seen)  # never sent to Groq


def test_f139_the_view_carries_the_key_shapes_for_the_paste(api: Any) -> None:
    client, _srv, _settings = api
    shapes = {s["prefix"]: s["preset"] for s in client.get("/api/settings/ai-models").json()["key_shapes"]}
    assert shapes["gsk_"] == "groq" and shapes["AIza"] == "gemini" and shapes["sk-or-"] == "openrouter"
    assert shapes["sk-ant-"] == "claude" and shapes["sk-"] == "openai"
    prefixes = list(shapes)
    assert prefixes.index("sk-ant-") < prefixes.index("sk-") and prefixes.index("sk-or-") < prefixes.index("sk-")


def test_f139_other_openai_compatible_is_never_switched(api: Any) -> None:
    from app.api.ai_models import switched_to

    _client, _srv, settings = api
    assert switched_to("sk-FAKE-000", "custom", settings) is None
    assert switched_to("gsk_FAKE-000", "groq", settings) is None
    assert switched_to("gsk_FAKE-000", "openai", settings) == "groq"


# --- F140: only a definite auth failure refuses a key ----------------------------------------------------------------
def _gemini_post_fails(status: int, detail: str = "The model is overloaded. Please try again later.") -> Any:
    import httpx

    def reply(request: Any) -> Any:
        if request.method == "GET":
            return ok_reply(request)
        return httpx.Response(status, json={"error": {"code": status, "message": detail, "status": "UNAVAILABLE"}})

    return reply


@pytest.mark.parametrize("status", [503, 500, 429])
def test_f140_a_busy_provider_saves_the_row_as_not_checked_yet(api: Any, status: int) -> None:
    """8 Dec: "Gemini is busy right now (Google error 503). Your key is fine. Try again in a minute." and the key was
    not saved."""
    client, srv, _settings = api
    srv.reply = _gemini_post_fails(status)
    got = client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY}).json()
    assert got["ok"] is True and got["code"] == "pending", got["message"]
    row = got["view"]["rows"][0]
    # Fix round 8 (F154): a 429 reads "Rate limited · back at hh:mm", never "provider busy"
    lead = "Rate limited · back at " if status == 429 else "Not checked yet: provider busy, will retry"
    assert row["provider"] == "Gemini" and row["status_text"].startswith(lead)
    router = client.app.state.orchestrator.router
    assert all(not p.is_cloud for p in router.chain("cloud"))  # not used until it answers


def test_f140_a_wrong_key_is_still_refused(api: Any) -> None:
    import httpx

    client, srv, settings = api
    srv.reply = lambda request: httpx.Response(401, json={"error": {"message": "API key not valid"}})
    got = client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY}).json()
    assert got["ok"] is False and got["message"].startswith("Wrong key")
    assert not (settings.workspace_data_dir() / "ai_models.json").exists()


async def test_f140_the_background_recheck_uses_the_row_once_it_answers(api: Any) -> None:
    from app.api.ai_models import recheck_pending

    client, srv, _settings = api
    srv.reply = _gemini_post_fails(503)
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    assert await recheck_pending(client.app) == 0  # still busy: it waits for the next round
    assert client.get("/api/settings/ai-models").json()["rows"][0]["status"] == "pending"
    srv.reply = ok_reply  # Gemini answers again
    assert await recheck_pending(client.app) == 1
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["status_text"] == "Ready"
    router = client.app.state.orchestrator.router
    assert router.chain("cloud")[0].is_cloud and router.chain("cloud")[0].name == "gemini"


async def test_f140_a_recheck_that_is_refused_shows_key_failed(api: Any) -> None:
    import httpx

    from app.api.ai_models import recheck_pending

    client, srv, _settings = api
    srv.reply = _gemini_post_fails(503)
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    srv.reply = lambda request: httpx.Response(401, json={"error": {"message": "API key not valid"}})
    await recheck_pending(client.app)
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["status"] == "failed" and row["status_text"].startswith("Key failed")
