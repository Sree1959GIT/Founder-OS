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
from tests.test_meeting_golden import finance as finance_fixture

finance = finance_fixture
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


# --- F146: a switch is shown, not spoken -----------------------------------------------------------------------------
async def _meeting(finance: Any) -> tuple[Any, Any, list[str], list[dict[str, Any]]]:
    from app.llm.model_list import ModelListData, ModelPool
    from tests.test_fix_round4 import _mid_findings

    session, _wire, manager, _voices = await _mid_findings("always", finance)
    manager.orchestrator.router.pool = ModelPool(ModelListData(), {})
    said: list[str] = []
    shown: list[dict[str, Any]] = []
    manager._say = lambda _session, text, **_kw: said.append(text)
    real_emit = manager._emit

    def emit(target: Any, type_: Any, **data: Any) -> None:
        if data.get("kind") == "switching":
            shown.append(data)
        real_emit(target, type_, **data)

    manager._emit = emit
    return session, manager, said, shown


async def test_f146_a_move_to_the_next_row_flashes_a_badge_and_says_nothing(finance: Any) -> None:
    from app.llm.fake import FakeProvider

    session, manager, said, shown = await _meeting(finance)
    try:
        gemini = FakeProvider(name="gemini", model="gemini-3.8-flash", is_cloud=True)
        groq2 = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True)
        manager._usage_limit("groq", to=groq2)  # the same provider's next row
        manager._usage_limit("groq", to=gemini)  # another provider
        manager._usage_limit("groq", to=gemini)  # the same switch again within 4 s: one badge
        assert said == []
        assert [d["text"] for d in shown] == [
            "Switching to Groq · openai/gpt-oss-120b",
            "Switching to Gemini · gemini-3.8-flash",
        ]
        assert all(d["chatter"] is True for d in shown)  # never spoken, never a conversation line
    finally:
        await session.close()


async def test_f146_only_the_fall_back_to_local_is_said_once_per_meeting(finance: Any) -> None:
    from app.conversation.manager import LIMIT_SWITCH

    session, manager, said, shown = await _meeting(finance)
    try:
        local = manager.orchestrator.router.local
        manager._usage_limit("groq", to=local)
        manager._usage_limit("gemini", to=local)
        assert said == ["I'm switching to local mode for now."] == [LIMIT_SWITCH]
        assert shown[0]["text"] == f"Switching to Local · {local.model}"  # F146 round 7: the local model named
    finally:
        await session.close()


def test_f146_the_spec_text_is_replaced() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "docs" / "design"
    spec = (root / "MEETING_SPEC.md").read_text(encoding="utf-8")
    lite = (root / "M7H_LITE.md").read_text(encoding="utf-8")
    assert "Switching to <row label>" in spec and "I'm switching to local mode for now." in spec
    assert "We're hitting the {provider}" not in spec and "We're hitting the Groq usage limit" not in spec
    assert "Switching to <row label>" in lite and "A switch is said once per meeting" not in lite


# --- F147: no invented raised hands; F120 again: paraphrased caveats -------------------------------------------------
def _person(kind: str, name: str, text: str, facts: list[float] | None = None) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[], facts=facts or []
    )


def _table(*people: Any) -> list[Any]:
    from types import SimpleNamespace

    from app.voice import boardroom

    frame = SimpleNamespace(subject="Dubai office", currency="USD", options=[])
    result = SimpleNamespace(agents=list(people), decision_frame=frame, status="done", verification=None)
    return boardroom.agenda_lines(result, open_line=False)


def test_f147_the_9_dec_case_no_point_for_a_runway_figure_already_given() -> None:
    """9 Dec: "Librarian, you had a point?" with no hand raised, and she repeated the Financial Analyst's runway."""
    from app.voice import boardroom

    lines = _table(
        _person(
            "financial_analyst",
            "Financial Analyst",
            "Our runway is 14.3 months at the current burn. The office adds rent and two salaries. "
            "Costs are from the ledger.",
            [14.3],
        ),
        _person(
            "librarian",
            "Librarian",
            "No earlier decision on Dubai is on record. Last memo was about hiring in London. "
            "With 14.3 months of cash left, there is time to test the market.",
            [14.3],
        ),
    )
    texts = [line.text for line in lines]
    assert boardroom.you_had_a_point("librarian") not in texts, texts
    assert not any("14.3" in line.text for line in lines if line.speaker == "librarian"), texts
    # every "you had a point?" follows a line that raised that agent's hand, and brings a point not made before
    for i, line in enumerate(lines):
        if line.kind == "give" and line.gives:
            assert lines[i - 1].hand == line.gives or line.hand == line.gives, (i, texts)


def test_f147_a_real_new_point_still_gets_the_floor() -> None:
    from app.voice import boardroom

    lines = _table(
        _person(
            "financial_analyst", "Financial Analyst", "Our runway is 14.3 months. Costs are from the ledger.", [14.3]
        ),
        _person(
            "market_scout",
            "Market Scout",
            "Demand for support staff in Dubai is rising. Rival firms already serve the free zones. "
            "Visa processing takes about six weeks.",
        ),
    )
    texts = [line.text for line in lines]
    assert boardroom.you_had_a_point("market_scout") in texts, texts


async def test_f147_a_give_line_whose_hand_never_went_up_is_not_said(finance: Any) -> None:
    """At speaking time: if the line that raises the hand was dropped (never heard), the Advisor does not say
    "<Agent>, you had a point?" and that agent's add is not said either."""
    from app.voice import boardroom
    from app.voice.session import _Say
    from tests.test_meeting_golden import golden

    session, _wire, _manager, _voices = golden(finance, "always")
    try:

        def line(text: str, speaker: str, **kw: Any) -> Any:
            return _Say(lane="answer", run_id=None, turn=None, epoch=0, text=text, speaker=speaker, **kw)

        give = line(boardroom.you_had_a_point("librarian"), "advisor", gives="librarian", kind="give")
        add = line("With 14.3 months of cash left there is time.", "librarian", kind="add")
        assert session._hand_check(give) is False and session._hand_check(add) is False
        raised = line("Anything to add before I sum up?", "advisor", hand="market_scout")
        assert session._hand_check(raised) is True
        give_ok = line(boardroom.you_had_a_point("market_scout"), "advisor", gives="market_scout", kind="give")
        assert session._hand_check(give_ok) is True
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("No new revenues assumed.", "Assumes no new revenue."),
        ("Costs only; no new revenue is assumed.", "COSTS ONLY - NO NEW REVENUES ASSUMED!"),
        ("Rents are estimates for you to confirm.", "Rent is an estimate for you to confirm."),
    ],
)
def test_f120_paraphrased_caveats_count_as_the_same(first: str, second: str) -> None:
    from app.voice.boardroom import repeats

    assert repeats(second, [first]) and repeats(first, [second])


def test_f120_a_caveat_is_said_once_and_shown_once_on_the_card() -> None:
    from app.voice import boardroom

    analyst = _person(
        "financial_analyst",
        "Financial Analyst",
        "The office costs more than the pilot. No new revenues assumed. Rent is from local listings. "
        "Assumes no new revenue. Costs only: no new revenue from this decision is assumed.",
    )
    # fix round 8 (F120): the model's restatements are dropped; the app's caveat is the one left
    assert sum("revenue" in s.lower() for s in boardroom.statements(analyst)) == 1
    card = boardroom.presenter_card(analyst)
    assert card is not None
    shown = [card["headline"], *card["points"]]
    assert sum("revenue" in p.lower() for p in shown) <= 1, shown
    regulator = _person("regulatory_tax", "Regulatory & Tax", "Assumes no new revenue. Check the licence rules first.")
    lines = _table(analyst, regulator)
    said = [line.text for line in lines if line.speaker != "advisor"]
    assert sum("revenue" in t.lower() for t in said) <= 1, said


def test_f120_the_negation_still_matters() -> None:
    from app.voice.boardroom import repeats

    assert not repeats("New revenue is assumed from month three.", ["No new revenue is assumed."])


# --- F148: the right source per agent ---------------------------------------------------------------------------------
def test_f148_market_scout_attributes_a_regulatory_tax_brain_finding() -> None:
    from app.knowledge.brains import attribute_borrowed, borrowed_from

    text = (
        "Free-zone licences take about four weeks [agents/regulatory_tax/found.md]. "
        "Rival firms already serve the free zones [market/dubai.md]. "
        "Demand is rising [agents/market_scout/found.md]."
    )
    got = attribute_borrowed(text, "market_scout")
    assert got.startswith("Regulatory & Tax found: Free-zone licences take about four weeks")
    assert "Market Scout found" not in got and "found: Rival" not in got and "found: Demand" not in got
    assert attribute_borrowed(got, "market_scout") == got  # said once
    assert borrowed_from("agents/regulatory_tax/found.md", "market_scout") == "regulatory_tax"
    assert borrowed_from("default/agents/market_scout/notes.md", "market_scout") is None
    assert borrowed_from("market/dubai.md", "market_scout") is None


def test_f148_the_card_never_shows_another_agents_brain_as_her_source() -> None:
    from types import SimpleNamespace

    from app.voice import boardroom

    scout = SimpleNamespace(
        type="market_scout",
        name="Market Scout",
        status="done",
        text="Regulatory & Tax found: Free-zone licences take about four weeks. Rival firms already serve the zones.",
        artifacts=[],
        facts=[],
        citations=[
            SimpleNamespace(path="agents/regulatory_tax/found.md", heading="Regulatory & Tax brain"),
            SimpleNamespace(path="market/dubai.md", heading="Dubai market notes"),
        ],
    )
    card = boardroom.presenter_card(scout)
    assert card is not None
    assert "Regulatory & Tax brain" not in card["source"]
    assert card["source"] == "Dubai market notes · Regulatory & Tax found"


def test_f148_her_own_brain_never_records_another_agents_brain_as_her_source(tmp_path: Any) -> None:
    from types import SimpleNamespace

    from app.knowledge import brains

    vault = SimpleNamespace(vault=SimpleNamespace(root=tmp_path), brains_enabled=True)
    assert brains.enabled(vault)
    result = SimpleNamespace(
        text="Regulatory & Tax found: Free-zone licences take about four weeks.",
        citations=[SimpleNamespace(path="agents/regulatory_tax/found.md"), SimpleNamespace(path="market/dubai.md")],
    )
    brains.remember_result(vault, "market_scout", "Should we open a Dubai office?", result)
    found = (tmp_path / "agents" / "market_scout" / "found.md").read_text(encoding="utf-8")
    assert "[[market/dubai]]" in found and "regulatory_tax" not in found


def test_f148_the_role_card_says_whose_sources_are_whose() -> None:
    from app.agents import role_cards

    assert "never present it as your own source" in role_cards.prompt_block("market_scout")


# --- F149: owner turns in the transcript ------------------------------------------------------------------------------
def _rows(md: Any) -> list[list[str]]:
    lines = md.read_text(encoding="utf-8").splitlines()
    rows = [line for line in lines if line.startswith("| ") and ":" in line[:12]]
    return [[c.strip() for c in line.strip("|").split(" | ")] for line in rows]


def test_f149_an_owner_row_says_who_what_and_how(tmp_path: Any) -> None:
    from app.conversation.record import MeetingRecord

    record = MeetingRecord("r1", "Dubai office", folder=tmp_path, owner_name=lambda: "Sreedhar")
    record.note("founder", "Hang on. What does runway mean?", floor="open", via="voice")
    record.note("advisor", "Runway is how long the cash lasts.", floor="open")
    record.note("founder", "What about rent?", floor="open", via="typed")
    md = record.paths()[1]
    assert "| Time | Speaker | Line | Via | Floor | Answered by run |" in md.read_text(encoding="utf-8")
    rows = _rows(md)
    assert [r[1:4] for r in rows] == [
        ["Owner (Sreedhar)", "Hang on. What does runway mean?", "voice"],
        ["the Advisor", "Runway is how long the cash lasts.", ""],
        ["Owner (Sreedhar)", "What about rent?", "typed"],
    ]
    assert MeetingRecord("r2", "x", owner_name=lambda: "").owner_label() == "Owner"


async def test_f149_every_owner_turn_in_a_meeting_is_a_row_voice_or_typed(finance: Any, tmp_path: Any) -> None:
    from tests.test_fix_round4 import _mid_findings
    from tests.test_meeting_golden import say

    session, _wire, manager, _voices = await _mid_findings("always", finance)
    try:
        state = manager.session(session.session_id)
        assert state.record is not None
        state.record.folder = tmp_path
        state.record.owner_name = lambda: "Sreedhar"
        await say(session, "Hang on. What does runway mean?")  # typed in the panel (no recogniser time)
        loop = asyncio.get_running_loop()
        await session._take_turn("Go on", loop.time(), 140.0)  # heard by the recogniser; handled by the voice itself
        await session._take_turn("What about the rent there?", loop.time(), 150.0)
        await asyncio.sleep(0.3)
        owner = [r for r in _rows(state.record.paths()[1]) if r[1].startswith("Owner")]
        assert sorted((r[1], r[2], r[3]) for r in owner) == sorted(  # the typed control is taken asynchronously
            [
                ("Owner (Sreedhar)", "Hang on. What does runway mean?", "typed"),
                ("Owner (Sreedhar)", "Go on", "voice"),
                ("Owner (Sreedhar)", "What about the rent there?", "voice"),
            ]
        ), owner
    finally:
        await session.close()
