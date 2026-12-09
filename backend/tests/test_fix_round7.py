"""Fix round 7 on PR #22 (founder test 9 Dec, meeting run_9756a7242a, rows 04:29-04:32 UTC): F150, F146, F151, F147,
F120, F149, F152 and F153. Fake providers and fake keys only; no real key.

Each test failed on 903e9ad (the head before this round) and passes now; see HANDOVER "Fix round 7".
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

from app.conversation.intent import IntentRouter
from app.conversation.manager import LIMIT_SWITCH, Asked
from app.llm.fake import FakeProvider
from tests.test_fix_round5 import GEMINI_KEY, ok_reply
from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_m7h_lite import api as api_fixture
from tests.test_meeting_golden import finance as finance_fixture

finance = finance_fixture
secured = secured_fixture
api = api_fixture

ROOT = Path(__file__).resolve().parents[2]


def _owner_turn(messages: list[Any]) -> str:
    user = str(messages[-1].content)
    return user.split("## The owner just said\n", 1)[-1].split("\n\nReturn the JSON", 1)[0].strip()


def _model(table: dict[str, dict[str, Any]], seen: list[str] | None = None) -> FakeProvider:
    """An understanding step that answers from `table` (owner phrase -> what it means); `seen` keeps each prompt."""

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        if seen is not None:
            seen.append(str(messages[-1].content))
        meant = table.get(_owner_turn(messages))
        return json.dumps({"reply": "", "confidence": 0.9, **meant}) if meant is not None else "not json"

    return FakeProvider(default=answer)


class Switchable:
    """The understanding step's model: the cloud one, until a switch hands the turn to the local one."""

    def __init__(self, cloud: FakeProvider, local: FakeProvider) -> None:
        self.cloud, self.local, self.now = cloud, local, cloud

    def __call__(self) -> FakeProvider:
        return self.now


async def _meeting(finance: Any) -> tuple[Any, Any, Any]:
    from tests.test_fix_round4 import _mid_findings

    session, _wire, manager, _voices = await _mid_findings("always", finance)
    return session, manager, manager.session(session.session_id)


# --- F150: context survives a model switch ----------------------------------------------------------------------------
OFFER = "The Financial Analyst can walk you through the runway. Does that sound good?"


async def test_f150_b_can_somebody_explain_x_goes_straight_to_its_agent(finance: Any) -> None:
    """04:31:49 "Can somebody explain more about the runway?": she offered the Financial Analyst ("Does that sound
    good?"). The runway is the Financial Analyst's: it goes to him at once, never to an offer."""
    session, manager, state = await _meeting(finance)
    try:
        ask = "Can somebody explain more about the runway?"
        manager.router = IntentRouter(lambda: _model({ask: {"action": "chat", "reply": OFFER}}), timeout_s=2.0)
        outcome = await manager.turn(session.session_id, ask)
        assert outcome.talking_to == "financial_analyst", outcome
        assert "sound good" not in outcome.reply.lower()
        assert state.asked is None
    finally:
        await session.close()


async def test_f150_a_and_c_a_yes_after_a_switch_answers_her_latest_offer(finance: Any) -> None:
    """The offer is app state: the call falls to local between her offer and his "Yes"; the local model (which read
    the "Yes" as a deeper look, as on 9 Dec) does not decide it, and the yes hands his question to the agent offered,
    never an earlier question of hers."""
    session, manager, state = await _meeting(finance)
    try:
        ask = "Could we hear more on this from the team?"
        offer = "The Financial Analyst can take you through it. Shall I bring them in?"
        cloud = _model({ask: {"action": "chat", "reply": offer}})
        local = _model({"Yes": {"action": "offer_deeper_look"}})  # the local model's misread of the bare yes
        pick = Switchable(cloud, local)
        manager.router = IntentRouter(pick, timeout_s=2.0)
        state.asked = Asked(kind="open", text="Shall we look at rent next?")  # an earlier question of hers
        outcome = await manager.turn(session.session_id, ask)
        assert outcome.reply == offer
        assert state.asked is not None and state.asked.kind == "offer" and state.asked.ref == "financial_analyst"
        pick.now = local  # the forced switch mid-meeting
        manager._usage_limit("groq", to=manager.orchestrator.router.local)
        assert state.asked.kind == "offer"  # a switch never resets what she was doing
        recent = [t.text for t in state.local.recent()]
        assert LIMIT_SWITCH not in recent  # the notice is said, but it is no turn of the thread for a model to answer
        yes = await manager.turn(session.session_id, "Yes")
        assert yes.talking_to == "financial_analyst", yes
    finally:
        await session.close()


async def test_f150_a_the_state_goes_to_whichever_model_answers_next(finance: Any) -> None:
    session, manager, _state = await _meeting(finance)
    try:
        seen: list[str] = []
        ask = "How long would the office take to pay back?"
        offer = "The Financial Analyst has the payback numbers. Want me to hand it to them?"
        manager.router = IntentRouter(lambda: _model({ask: {"action": "chat", "reply": offer}}, seen), timeout_s=2.0)
        await manager.turn(session.session_id, ask)
        manager._usage_limit("groq", to=manager.orchestrator.router.local)
        await manager.turn(session.session_id, "Hmm, what about rent?")
        prompt = seen[-1]
        assert "She offered to bring in financial_analyst" in prompt
        assert f"The owner's latest question: {ask}" in prompt
        assert "Agenda:" in prompt
    finally:
        await session.close()


def test_f150_explain_requests_and_offers_are_read_from_the_words() -> None:
    from app.conversation.handoff import explain_request, offered_agent

    assert explain_request("Can somebody explain more about the runway?") == "the runway"
    assert explain_request("Could someone explain the burn to me?") == "the burn"
    assert explain_request("Who can tell me more about visas?") == "visas"
    assert explain_request("Can anyone explain that?") is None  # no topic: not this rule
    assert explain_request("I want to speak to the Financial Analyst") is None
    assert offered_agent(OFFER) == "financial_analyst"
    assert offered_agent("The Financial Analyst covered the runway.") is None
    assert offered_agent("Should the Market Scout or the Financial Analyst go first?") is None


# --- F146: every switch is a badge; only the switch to local is said, once -------------------------------------------
async def test_f146_the_badge_names_the_local_model(finance: Any) -> None:
    from tests.test_fix_round6 import _meeting as meeting6

    session, manager, said, shown = await meeting6(finance)
    try:
        qwen = FakeProvider(name="ollama", model="qwen3:8b", is_cloud=False)
        gemini = FakeProvider(name="gemini", model="gemini-3.8-flash", is_cloud=True)
        manager._usage_limit("groq", to=gemini)
        manager._usage_limit("gemini", to=qwen)
        assert [d["text"] for d in shown] == ["Switching to Gemini · gemini-3.8-flash", "Switching to Local · qwen3:8b"]
        assert said == [LIMIT_SWITCH]
    finally:
        await session.close()


def test_f146_a_model_never_says_a_switch_of_its_own() -> None:
    from app.conversation.handoff import without_switch_talk

    assert without_switch_talk("Got it, I'll switch over to local mode.") == ""
    assert (
        without_switch_talk("Got it, I'll switch over to local mode. The runway is 14.3 months.")
        == "The runway is 14.3 months."
    )
    assert without_switch_talk("Switching to the cloud model now. Let's go on.") == "Let's go on."
    assert without_switch_talk("We could move the office to Dubai.") == "We could move the office to Dubai."


async def test_f146_a_switch_line_written_by_a_model_is_not_said(finance: Any) -> None:
    session, manager, _state = await _meeting(finance)
    try:
        ask = "Okay, what now?"
        line = "Got it, I'll switch over to local mode."
        manager.router = IntentRouter(lambda: _model({ask: {"action": "chat", "reply": line}}), timeout_s=2.0)
        outcome = await manager.turn(session.session_id, ask)
        assert "switch" not in outcome.reply.lower(), outcome.reply
        assert manager._generated("Got it, I'll switch over to local mode. Let's carry on.") == "Let's carry on."
    finally:
        await session.close()


async def test_f146_generated_speech_drops_a_switch_line() -> None:
    from app.conversation.speech import Speech

    provider = FakeProvider(default=lambda *_: "Got it, I'll switch over to local mode. The team is on it.")
    speech = Speech(lambda: provider)
    out = await speech.render("The team is looking at it now.")
    assert "switch" not in out.lower(), out


def test_f146_the_spec_text_is_updated() -> None:
    spec = (ROOT / "docs" / "design" / "MEETING_SPEC.md").read_text(encoding="utf-8")
    lite = (ROOT / "docs" / "design" / "M7H_LITE.md").read_text(encoding="utf-8")
    for text in (spec, lite):
        assert "Switching to Local · qwen3:8b" in text and "Switching to Gemini · gemini-3.8-flash" in text
        assert "I'm switching to local mode for now." in text
        assert "never replaces or drops what she was doing" in text
        assert "Got it, I'll switch over to local mode" in text  # named as removed


# --- F151: pending rows -----------------------------------------------------------------------------------------------
def _busy(detail: str = "Resource has been exhausted (e.g. check quota).") -> Any:
    def reply(request: Any) -> Any:
        if request.method == "GET":
            return ok_reply(request)
        return httpx.Response(429, json={"error": {"code": 429, "message": detail, "status": "RESOURCE_EXHAUSTED"}})

    return reply


async def test_f151_a_recheck_shows_last_tried_and_the_providers_reason(api: Any) -> None:
    from app.api.ai_models import recheck_pending

    client, srv, _settings = api
    srv.reply = _busy()
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    await recheck_pending(client.app)
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    hhmm = datetime.now(UTC).astimezone().strftime("%H:%M")
    assert row["status"] == "pending"
    assert row["last_tried"] in (hhmm, datetime.now(UTC).astimezone().strftime("%H:%M"))
    # fix round 8 (F154): a 429 reads so; fix round 9 (F154 finished): Gemini's RESOURCE_EXHAUSTED is its free tier
    assert row["status_text"].startswith(("Rate limited · back at ", "Free-tier limit reached · "))
    assert row["status_tip"] and row["status_tip"] != row["status_text"]  # the provider's reason, in the tooltip


def test_f151_the_list_view_keeps_the_recheck_running(api: Any) -> None:
    client, srv, _settings = api
    srv.reply = _busy()
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    task = client.app.state.model_recheck
    task.cancel()
    client.get("/api/settings/ai-models")
    assert client.app.state.model_recheck is not task  # a re-check that stopped is started again


async def test_f151_a_refused_key_shows_key_failed_and_stays_so(api: Any) -> None:
    from app.api.ai_models import recheck_pending
    from app.api.settings import reapply

    client, srv, _settings = api
    srv.reply = _busy()
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    srv.reply = lambda request: httpx.Response(401, json={"error": {"message": "API key not valid"}})
    await recheck_pending(client.app)
    client.app.state.orchestrator.router.pool = None  # as after a restart: the states in memory are gone
    reapply(client.app)
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["status"] == "failed" and row["status_text"].startswith("Key failed: "), row


def test_f151_a_second_key_for_the_same_provider_gets_a_quiet_note(api: Any) -> None:
    client, srv, _settings = api
    srv.reply = ok_reply
    first = client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY}).json()
    assert first["ok"] and not first.get("hint")
    second = client.post(
        "/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY[:-4] + "ZZ99"}
    ).json()
    assert second["ok"] and second["hint"] == "Keys from the same account share one rate limit."


def _pool(*rows: tuple[Any, FakeProvider]) -> Any:
    from app.llm.model_list import ModelListData, ModelPool

    data = ModelListData(rows=[r for r, _ in rows])
    for row, provider in rows:
        provider.row_id = row.id  # type: ignore[attr-defined]
    return ModelPool(data, {row.id: p for row, p in rows})


async def test_f151_in_a_meeting_a_pending_row_is_tried_once_quietly_before_local() -> None:
    from app.llm.base import LLMError, Message
    from app.llm.model_list import ModelRow
    from app.llm.router import LLMRouter

    groq_row = ModelRow(preset="groq", model="openai/gpt-oss-120b", key_token="x")
    gemini_row = ModelRow(preset="gemini", model="gemini-3.8-flash", key_token="y", pending=True)
    groq = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True,
                        default=lambda *_: LLMError("429", status=429, detail="rate limit reached"))  # fmt: skip
    gemini = FakeProvider(name="gemini", model="gemini-3.8-flash", is_cloud=True, text="From Gemini.")
    local = FakeProvider(text="From Local.")
    router = LLMRouter(local, cloud_allowed=True)
    router.pool = _pool((groq_row, groq), (gemini_row, gemini))
    saved: list[Any] = []
    router.pool.on_row_changed = saved.append
    router.in_meeting = lambda: False
    assert [p.name for p in router.chain("cloud")] == ["groq", "fake"]  # outside a meeting: never tried
    router.in_meeting = lambda: True
    assert [p.name for p in router.chain("cloud")] == ["groq", "gemini", "fake"]
    got = await router.complete("cloud", [Message.user("hello")])
    assert got.text == "From Gemini."  # it answered: Ready from now on, and saved
    assert gemini_row.pending is False and saved == [gemini_row]
    assert router.pool.status(gemini_row) == "ready"


async def test_f151_a_pending_row_that_fails_is_not_tried_again_at_once() -> None:
    from app.llm.base import LLMError, Message
    from app.llm.model_list import ModelRow
    from app.llm.router import LLMRouter

    row = ModelRow(preset="gemini", model="gemini-3.8-flash", key_token="y", pending=True)
    gemini = FakeProvider(name="gemini", model="gemini-3.8-flash", is_cloud=True,
                          default=lambda *_: LLMError("busy", status=503, detail="overloaded"))  # fmt: skip
    router = LLMRouter(FakeProvider(text="From Local."), cloud_allowed=True)
    router.pool = _pool((row, gemini))
    router.in_meeting = lambda: True
    assert (await router.complete("cloud", [Message.user("hi")])).text == "From Local."
    assert [p.name for p in router.chain("cloud")] == ["fake"]  # once: the next try waits for the re-check
    assert row.pending is True and row.last_reason


# --- F147: the exact 9 Dec text -------------------------------------------------------------------------------------
def _person(kind: str, name: str, text: str, facts: list[float] | None = None) -> Any:
    return SimpleNamespace(
        type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[], facts=facts or [],
        artifacts=[],
    )  # fmt: skip


def test_f147_librarian_never_gets_a_point_for_the_analysts_runway_figure() -> None:
    """04:30:23 "Librarian, you had a point?" then "It involves a full Dubai office, which reduces runway by 2.07
    months" (the Financial Analyst's figure)."""
    from app.voice import boardroom
    from tests.test_fix_round6 import _table

    lines = _table(
        _person(
            "financial_analyst",
            "Financial Analyst",
            "Our runway is 14.3 months at the current burn. The office adds rent and two salaries. "
            "A full Dubai office reduces runway by 2.07 months.",
            [14.3, 2.07],
        ),
        _person(
            "librarian",
            "Librarian",
            "No earlier decision on Dubai is on record. Last memo was about hiring in London. "
            "It involves a full Dubai office, which reduces runway by 2.07 months.",
            [2.07],
        ),
    )
    texts = [line.text for line in lines]
    assert boardroom.you_had_a_point("librarian") not in texts, texts
    assert not any("2.07" in line.text for line in lines if line.speaker == "librarian"), texts


# --- F120: the exact card pair --------------------------------------------------------------------------------------
PAIR = (
    "Costs only: no new revenue from this decision is assumed.",
    "The cost implications are significant, and no new revenue is assumed from this decision.",
)


@pytest.mark.parametrize(
    "text",
    [
        f"{PAIR[0]} {PAIR[1]}",
        f"{PAIR[1]} {PAIR[0]}",
        f"**{PAIR[0]}**\n\n{PAIR[1]}",
        f"A full Dubai office costs more than the pilot. {PAIR[0]}\n{PAIR[1]} Rent is from local listings.",
    ],
)
def test_f120_the_analysts_card_shows_the_caveat_once(text: str) -> None:
    from app.voice import boardroom

    analyst = _person("financial_analyst", "Financial Analyst", text)
    card = boardroom.presenter_card(analyst)
    assert card is not None
    shown = [card["headline"], *card["points"]]
    assert sum("revenue" in p.lower() for p in shown) <= 1, shown
    said = boardroom.statements(analyst)
    assert sum("revenue" in s.lower() for s in said) == 1, said


def test_f120_the_text_guard_drops_the_pair_in_other_words() -> None:
    from app.agents.guards import without_repeats

    out = without_repeats(f"Runway falls to 12.2 months.\n{PAIR[0]}\n{PAIR[1]}")
    assert out.lower().count("no new revenue") == 1, out


# --- F149: every owner turn gets a row ------------------------------------------------------------------------------
async def test_f149_a_one_word_yes_said_over_her_line_gets_a_row(finance: Any, tmp_path: Any) -> None:
    """04:31:54: his reply to "Does that sound good?" had no row. Heard while she was still speaking it was taken as
    a listening noise (the speech resumed) and never reached the turn that writes the row."""
    from tests.test_fix_round6 import _rows

    session, _manager, state = await _meeting(finance)
    try:
        assert state.record is not None
        state.record.folder = tmp_path
        state.record.owner_name = lambda: "Sreedhar"
        state.asked = None  # 9 Dec: "Does that sound good?" was no registered question of hers
        session.offers.approval_run, session.offers.more = None, None
        assert session.manager.has_question(session.session_id, "Yes.") is False
        session.speaking_until = session.clock() + 5.0  # she is still saying her line
        session._audio_end = session.speaking_until
        session.stt.script = ["Yes."]
        await session._utterance(np.full(8000, 0.1, dtype=np.float32), session.clock(), 300.0, paused=True)
        await asyncio.sleep(0.2)
        owner = [r for r in _rows(state.record.paths()[1]) if r[1].startswith("Owner")]
        assert [(r[1], r[2], r[3]) for r in owner] == [("Owner (Sreedhar)", "Yes.", "voice")], owner
    finally:
        await session.close()


# --- F152: one file per meeting -------------------------------------------------------------------------------------
def test_f152_a_new_meeting_gets_a_new_file_and_a_continued_one_its_own_header(tmp_path: Any) -> None:
    from app.conversation.record import MeetingRecord

    def at(hh: int, mm: int) -> datetime:
        return datetime(2026, 12, 9, hh, mm, tzinfo=UTC)

    old = tmp_path / "2026-12-09-dubai-office.md"  # written before the Via column (5 columns)
    old.write_text("# Meeting: Dubai office\n\n| Time | Speaker | Line | Floor | Answered by run |\n", encoding="utf-8")
    first = MeetingRecord("run_a", "Dubai office", folder=tmp_path, started=at(2, 2), clock=lambda: at(2, 3))
    first.note("advisor", "Our objective: Dubai office?")
    second = MeetingRecord("run_9756a7242a", "Dubai office", folder=tmp_path, started=at(4, 29),
                           clock=lambda: at(4, 29))  # fmt: skip
    second.note("advisor", "Our objective: Dubai office?")
    paths = {first.paths()[1], second.paths()[1]}
    assert len(paths) == 2 and old not in paths
    md = second.paths()[1].read_text(encoding="utf-8")
    assert "run_9756a7242a" in md and "run_a" not in md
    second.clock = lambda: at(5, 10)
    second.continued()  # kept open, then continued
    second.note("founder", "Let's pick it up.", via="typed")
    md = second.paths()[1].read_text(encoding="utf-8")
    assert "## Continued 05:10" in md
    part = md.split("## Continued 05:10", 1)[1]
    assert "| Time | Speaker | Line | Via | Floor | Answered by run |" in part
    rows = [line for line in md.splitlines() if line.startswith("| ")]
    assert all(line.count(" | ") == 5 for line in rows), rows  # every row and header has the same 6 columns


def test_f152_two_meetings_in_the_same_minute_never_share_a_file(tmp_path: Any) -> None:
    from app.conversation.record import MeetingRecord

    when = datetime(2026, 12, 9, 4, 29, tzinfo=UTC)
    one = MeetingRecord("run_one", "Dubai office", folder=tmp_path, started=when)
    one.note("advisor", "First.")
    two = MeetingRecord("run_two", "Dubai office", folder=tmp_path, started=when)
    two.note("advisor", "Second.")
    assert one.paths()[1] != two.paths()[1]
    assert "First." not in two.paths()[1].read_text(encoding="utf-8")


# --- F153: People & Ops speaks naturally; whole points on the card ---------------------------------------------------
PEOPLE_OPS = (
    "Owner: You (People & Ops)\n"
    "Trade-off: you would pause the London hiring for a quarter.\n"
    "Key person: the support lead who would move to Dubai.\n"
    "First steps:\n1. Post the two support roles.\n2. Check visa timing with your adviser.\n3. Set up a trial rota."
)


def test_f153_people_and_ops_speaks_one_or_two_natural_sentences() -> None:
    from app.voice import boardroom
    from app.voice.spoken import meeting_turn

    people = _person("people_ops", "People & Ops", PEOPLE_OPS)
    said = boardroom.finding(people)
    spoken = " ".join(said)
    assert 1 <= len(said) <= 2, said
    for raw in ("Owner:", "Trade-off:", "First steps:", "(People & Ops)", "1."):
        assert raw not in spoken, spoken
    assert spoken.startswith("You would own this."), spoken
    turn = meeting_turn(PEOPLE_OPS)
    assert "Owner:" not in turn and "First steps" not in turn and not turn.endswith("1."), turn


def test_f153_the_card_shows_whole_points_never_cut_mid_field() -> None:
    from app.voice import boardroom

    card = boardroom.presenter_card(_person("people_ops", "People & Ops", PEOPLE_OPS))
    assert card is not None
    shown = [card["headline"], *card["points"]]
    assert "Trade-off: you would pause the London hiring for a quarter" in shown
    assert "Key person: the support lead who would move to Dubai" in shown
    assert "Step 1: Post the two support roles" in shown
    assert not any(p.endswith("…") or p.rstrip().endswith(":") for p in shown), shown
