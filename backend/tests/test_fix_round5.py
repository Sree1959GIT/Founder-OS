"""Fix round 5 on PR #22 (founder test on 9031bec, 8 Dec evening): F139-F142. Each test failed on 9031bec."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.conversation.intent import IntentRouter, TurnState, Understood, mend
from app.conversation.intent_eval import evaluate, fake_qwen, load
from app.conversation.manager import named_in
from app.llm.fake import FakeProvider
from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_meeting_golden import finance as finance_fixture
from tests.test_meeting_golden import golden

finance = finance_fixture
secured = secured_fixture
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
        assert outcome.reply.endswith("Is that right?") and decision in outcome.reply, outcome.reply
        assert manager.session(session.session_id).asked.kind == "intent"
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
    assert len(f141) == 8 and {r["text"] for r in f141} >= {t for t, _ in FOUNDER}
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
