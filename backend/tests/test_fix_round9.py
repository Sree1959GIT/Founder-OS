"""Fix round 9 on PR #22 (founder test 9 Dec 21:31-21:49 IST on 87b8611): gate coverage on every renderer, F165,
F160, F161, F162, F166, F163, F150, F164, F167 and F154. Fake providers and fake keys only. Quoted texts are the
founder's, exact.

Each test failed on 87b8611 (the head before this round) and passes now; see HANDOVER "Fix round 9".
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest

from app.agents.decision_frame import COSTS_ONLY
from app.agents.events import Artifact, EventBus
from app.agents.runtime import AgentResult
from app.conversation import gate
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_fix_round5 import GEMINI_KEY, ok_reply
from tests.test_m7a_ai_model import secured as secured_fixture
from tests.test_m7g2b import finance as finance_fixture
from tests.test_m7h_lite import api as api_fixture
from tests.test_meeting_golden import DEEPER, golden, said_after, say, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture
secured = secured_fixture
api = api_fixture

# The founder's findings-panel texts (9 Dec 21:31-21:49 IST).
ANALYST_PANEL = "Costs only: no new revenue from this decision is assumed. Costs only; no new revenue is assumed."
SCOUT_PANEL = (
    "Two rivals opened offices in the free zone this year [decisions/2026-12-06-open-office-dubai.md]. "
    "Rents in the free zones keep rising."
)
SAME_TEXT = f"{ANALYST_PANEL} {SCOUT_PANEL}"
CAVEAT = re.compile(r"no new revenue", re.I)


def _person(kind: str, name: str, text: str, **extra: Any) -> Any:
    return SimpleNamespace(
        type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[], facts=[], **extra
    )


def _clean_output(out: str, where: str, *, whole: bool = True) -> None:
    assert len(CAVEAT.findall(out)) <= 1, (where, out)
    assert "Costs only;" not in out, (where, out)
    assert "[decisions/" not in out and "【" not in out, (where, out)
    if whole:  # the memo moves a sentence with no source to "Open numbers to confirm": its own rule
        assert "Two rivals opened offices in the free zone this year" in out, (where, out)


# --- Gate coverage: the same text through every renderer ----------------------------------------------------------
async def test_gate_coverage_the_same_text_through_every_renderer(finance: Any) -> None:
    """Speech, presenter card, findings panel, Home narration and memo all pass the one gate."""
    from app.agents.specialists import MemoDraft, render_body

    # 1. speech (the voice session's line queue)
    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session._say("conversation", SAME_TEXT, None, None)
        await said_after(wire, 0, lambda t: "Two rivals" in t, 10)
        spoken = next(t for t in texts(wire) if "Two rivals" in t)
        _clean_output(spoken, "speech")
        # 4. Home narration (the manager's lane line)
        state = manager.session(session.session_id)
        seen: list[str] = []
        manager.bus.subscribe_sync = None
        before = len(manager.bus.history())
        manager._say(state, SAME_TEXT)
        seen = [str(e.data.get("text")) for e in manager.bus.history()[before:] if e.type == "narration"]
        assert seen, "no narration"
        _clean_output(seen[-1], "narration")
    finally:
        await session.close()
    # 2. presenter card
    card = boardroom.presenter_card(_person("market_scout", "Market Scout", SAME_TEXT, artifacts=[]))
    assert card is not None
    _clean_output(" ".join([card["headline"], *card["points"]]), "card")
    # 3. findings panel (the run result as the API sends it)
    result = AgentResult(agent_id="a1", type="financial_analyst", name="Financial Analyst", brief="", text=SAME_TEXT)
    _clean_output(result.model_dump()["text"], "findings panel")
    _clean_output(result.model_dump_json(), "findings panel json")
    # 5. memo
    upstream = [AgentResult(agent_id="a2", type="financial_analyst", name="Financial Analyst", brief="",
                            text=SAME_TEXT, verified=True)]  # fmt: skip
    body = render_body(MemoDraft(title="Dubai office", decision="Open a pilot.", context=SAME_TEXT), upstream)
    team = body.split("## Team findings", 1)[1]
    _clean_output(team, "memo findings", whole=False)
    _clean_output(body.split("## Context", 1)[1].split("##", 1)[0], "memo context")


def test_gate_coverage_founder_findings_texts() -> None:
    assert gate.findings(ANALYST_PANEL) == COSTS_ONLY
    assert "[decisions/" not in gate.findings(SCOUT_PANEL)
    result = AgentResult(agent_id="a", type="market_scout", name="Market Scout", brief="", text=SCOUT_PANEL)
    assert (
        result.model_dump()["text"] == "Two rivals opened offices in the free zone this year. Rents in the free "
        "zones keep rising."
    )


# --- F165: every presenting agent shows its card ------------------------------------------------------------------
QUOTA = "RESOURCE_EXHAUSTED"
DA_TEXT = (
    "The demand is unproven because only three clients asked. A pilot would show whether they pay for local support."
)
SCOUT_TEXT = "Two rivals opened offices in the free zone this year. Rents in the free zones keep rising."


@pytest.mark.parametrize(
    ("kind", "name", "text"),
    [("devils_advocate", "Devil's Advocate", DA_TEXT), ("market_scout", "Market Scout", SCOUT_TEXT)],
)
def test_f165_a_presenting_agent_with_two_sentences_shows_a_card(kind: str, name: str, text: str) -> None:
    """9 Dec: cards vanished for every agent but Regulatory & Tax: an agent whose sentences were all said aloud got no
    card. The card lists 2-3 short whole-sentence points; only reading it out word for word is wrong."""
    agent = _person(kind, name, text, artifacts=[])
    report = " ".join(boardroom.finding(agent))
    card = boardroom.presenter_card(agent, report)
    assert card is not None, "card missing"
    shown = [card["headline"], *card["points"]]
    assert 2 <= len(shown) <= 4, card
    assert all(s.endswith((".", "!")) and "…" not in s for s in shown), card
    spoken = " ".join(boardroom.in_other_words(boardroom.finding(agent), card, text))
    assert not boardroom.reads_card(spoken, card), (spoken, card)


def test_f165_the_agenda_gives_every_reporter_a_card_and_explains_it() -> None:
    people = [
        _person("devils_advocate", "Devil's Advocate", DA_TEXT, artifacts=[]),
        _person("market_scout", "Market Scout", SCOUT_TEXT, artifacts=[]),
        _person(
            "librarian",
            "Librarian",
            "We decided against a Dubai office in 2024. The reason was the cost.",
            artifacts=[],
        ),
    ]
    frame = SimpleNamespace(subject="Dubai office", currency="USD", options=[])
    result = SimpleNamespace(agents=people, decision_frame=frame, status="done", verification=None)
    lines = boardroom.agenda_lines(result, open_line=False)
    reports = [line for line in lines if line.kind == "report"]
    assert reports
    for line in reports:
        assert line.card, f"card missing for {line.speaker}"
        assert not boardroom.reads_card(line.text, line.card), (line.text, line.card)


def test_f165_the_headline_is_never_a_fragment_or_raw_markdown() -> None:
    card = gate.card(
        {"title": "Regulatory & Tax", "headline": "*Who can confirm?* Your finance team.", "points": ["A licence."]}
    )
    assert card is not None
    assert card["headline"] == "Your finance team can confirm.", card
    assert "*" not in card["headline"]
    other = gate.card({"title": "Reg", "headline": "Who checks it?", "points": ["**A trade licence** takes weeks."]})
    assert other is not None and other["headline"] == "A trade licence takes weeks.", other


# --- F160: the greeting is said whole and listening starts ----------------------------------------------------------
GREETING = "Good evening, Sreedhar. I'm using your Groq key, which is paid. You can switch to local in Settings."


def test_f160_app_lines_pass_the_gate_whole() -> None:
    from app.voice.session import PROVIDER_LABELS

    groq = PROVIDER_LABELS["groq"]
    notice = gate.app_line(f"I'm using your {groq} key, which is paid. You can switch to local in Settings.")
    line = f"Good evening, Sreedhar. {notice}"
    assert gate.line(line, replying=False) == GREETING
    assert gate.line(line) == GREETING


async def test_f160_a_line_the_gate_drops_whole_still_ends_the_turn(finance: Any) -> None:
    """Whatever the gate drops, the voice turn ends and listening starts again (the state never stays thinking)."""
    from app.voice.metrics import TurnMetric

    session, _wire, _manager, _voices = golden(finance, mode="duplex")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session._set_state("thinking")
        turn = TurnMetric(session_id=session.session_id)
        await session._say("conversation", "Got it, let's shift into local mode for now.", None, turn)
        assert session.state == "listening", session.state
    finally:
        await session.close()


async def test_f160_a_stock_phrase_over_the_greeting_never_cuts_it(finance: Any) -> None:
    """The greeting stopped after its first part: a "Thank you." Whisper made of the pause took the turn. It is
    dropped and the greeting goes on."""
    session, wire, manager, _voices = golden(finance)
    router = manager.orchestrator.router
    router.cloud = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True)
    router.cloud_allowed = True
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 21, "place": "home"})
        await wait_for(lambda: len(texts(wire)) >= 1, 10)
        session.stt.script = ["Thank you."]
        await session._utterance(np.full(8000, 0.005, dtype=np.float32), session.clock(), 500.0, paused=False)
        await wait_for(lambda: len(texts(wire)) >= 2, 10)
        assert texts(wire)[0] == GREETING
        assert not [m for m in wire.of("turn") if "Thank you" in str(m.get("text"))]
    finally:
        await session.close()


# --- F164: a stock phrase from short or quiet audio is no turn ------------------------------------------------------
def test_f164_stock_phrase_rule() -> None:
    from app.voice.session import stock_phrase

    assert stock_phrase("Thank you.", 600.0, 0.1)
    assert stock_phrase("Thanks for watching.", 3000.0, 0.005)
    assert not stock_phrase("Thank you.", 2500.0, 0.2)  # said clearly and at length: a real thank you
    assert not stock_phrase("Thank you, that helps a lot.", 600.0, 0.005)
    assert not stock_phrase("Yes.", 400.0, 0.005)


async def test_f164_two_thank_yous_nobody_said_get_no_row_and_no_turn(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        noted: list[str] = []
        manager.note_owner = lambda _sid, text, via="": noted.append(text)  # type: ignore[method-assign]
        session.stt.script = ["Thank you.", "Thank you."]
        for _ in range(2):
            await session._utterance(np.full(8000, 0.004, dtype=np.float32), session.clock(), 700.0, paused=False)
        await asyncio.sleep(0.2)
        assert noted == []
        assert not wire.of("turn")
    finally:
        await session.close()


# --- F161: a spoken yes approves the team card -----------------------------------------------------------------------
async def test_f161_yes_to_want_a_deeper_look_starts_the_team_after_a_line_in_between(finance: Any) -> None:
    from tests.test_meeting_golden import DUBAI

    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, DUBAI)
        await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
        state = manager.session(session.session_id)
        state.asked = None  # a line in between (a model notice) closed her question, as on 9 Dec
        mark = len(texts(wire))
        await say(session, "Yes")
        await said_after(wire, mark, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        assert not any("missed that" in t for t in texts(wire)[mark:])
        state.asked = None  # and again before the team card's answer
        await say(session, "Yes.")
        run = manager.orchestrator.runs[state.run_id]
        await wait_for(lambda: run.approval.is_set(), 10)
        assert getattr(run, "approved", True) is not False
        assert not any("missed that" in t.lower() or "held the team back" in t.lower() for t in texts(wire)[mark:])
    finally:
        await session.close()


# --- F162: no line opens with "Got it" -----------------------------------------------------------------------------
def test_f162_no_line_opens_with_got_it() -> None:
    from app.conversation import counsel, speech
    from app.voice.meeting import GOT_IT

    assert gate.line("Got it. Market Scout, what do we know?") == "Market Scout, what do we know?"
    assert gate.line("Got it, the runway is 14.3 months.") == "The runway is 14.3 months."
    assert gate.line("Got it.") == "Okay."
    assert not GOT_IT.lower().startswith("got it")
    assert all(not a.lower().startswith("got it") for a in speech.ACKS)
    assert all(not r.lower().startswith("got it") for rs in counsel.REACTIONS.values() for r in rs)


# --- F166: the line, the badge and the header agree ------------------------------------------------------------------
async def test_f166_an_agent_alone_on_local_gets_no_line_and_the_header_says_so(finance: Any) -> None:
    from app.api.settings import with_local_agents
    from app.conversation.manager import LIMIT_SWITCH
    from tests.test_fix_round7 import _meeting

    session, manager, _state = await _meeting(finance)
    try:
        router = manager.orchestrator.router
        router.pool = SimpleNamespace(row_of=lambda _p: None)  # a list of models: no single-key stay-local
        before = len(manager.bus.history())
        manager._usage_limit("groq", to=router.local, agent="market_scout")
        said = [str(e.data.get("text")) for e in manager.bus.history()[before:] if e.type == "narration"]
        assert LIMIT_SWITCH not in said, said
        assert not router.stay_local
        header = with_local_agents({"text": "Groq · openai/gpt-oss-120b"}, router)
        assert header is not None and header["text"] == "Groq · openai/gpt-oss-120b · Market Scout on local"
        manager._usage_limit("groq", to=router.local, agent="advisor")
        said = [str(e.data.get("text")) for e in manager.bus.history()[before:] if e.type == "narration"]
        assert said.count(LIMIT_SWITCH) == 1, said
    finally:
        await session.close()


# --- F163: "continue" goes to the agent ------------------------------------------------------------------------------
async def test_f163_continue_goes_to_the_agent_being_talked_to(finance: Any) -> None:
    from tests.test_fix_round7 import _meeting

    session, manager, state = await _meeting(finance)
    try:
        await manager.turn(session.session_id, "I want to talk to Devil's Advocate")
        assert state.talking_to == "devils_advocate"
        outcome = await manager.turn(session.session_id, "Continue")
        assert outcome.talking_to == "devils_advocate", outcome
        assert "let's keep going" not in outcome.reply.lower() and "carry on" not in outcome.reply.lower()
    finally:
        await session.close()


async def test_f163_i_want_devils_advocate_to_continue(finance: Any) -> None:
    from tests.test_fix_round7 import _meeting

    session, manager, _state = await _meeting(finance)
    try:
        outcome = await manager.turn(session.session_id, "I want Devil's Advocate to continue")
        assert outcome.talking_to == "devils_advocate", outcome
        assert "Let's dive into the options" not in outcome.reply
    finally:
        await session.close()


async def test_f163_the_hand_over_is_followed_by_the_agents_whole_answer(finance: Any) -> None:
    from tests.test_fix_round4 import _mid_findings

    session, wire, _manager, _voices = await _mid_findings("always", finance)
    try:
        mark = len(texts(wire))
        await say(session, "I want Devil's Advocate to continue")
        await said_after(wire, mark, lambda t: t == boardroom.hand_over_to("devils_advocate"), 15)
        await wait_for(
            lambda: any(s == "devils_advocate" for s, _ in [(m.get("speaker"), m) for m in wire.of("say")[mark:]]), 30
        )
        after = [(m.get("speaker") or HOST, m["text"]) for m in wire.of("say")[mark:]]
        i = next(i for i, (_, t) in enumerate(after) if t == boardroom.hand_over_to("devils_advocate"))
        assert after[i + 1][0] == "devils_advocate", [(s, t[:50]) for s, t in after]
        assert after[i + 1][1].rstrip().endswith((".", "!", "?")), after[i + 1]
    finally:
        await session.close()


# --- F150: "understand more on X", "explain X", "tell me about X" ----------------------------------------------------
@pytest.mark.parametrize(
    "ask", ["I want to understand more on the runway", "Explain the runway", "Tell me about the runway"]
)
async def test_f150_phrasings_go_to_the_agent_who_owns_the_topic(finance: Any, ask: str) -> None:
    from app.conversation.handoff import explain_request
    from tests.test_fix_round7 import _meeting

    assert explain_request(ask) == "the runway"
    session, manager, _state = await _meeting(finance)
    try:
        outcome = await manager.turn(session.session_id, ask)
        assert outcome.talking_to == "financial_analyst", outcome
    finally:
        await session.close()


# --- F167: no offer of what the app cannot do -------------------------------------------------------------------------
def test_f167_no_web_search_offer() -> None:
    text = (
        "To size the market in Dubai, we'll need to run a web search. Let me know if you'd like me to do that. "
        "Two rivals opened offices there."
    )
    out = gate.clean(text)
    assert "web search" not in out.lower() and "let me know" not in out.lower(), out
    assert out == "Nothing in our records covers the market in Dubai. Two rivals opened offices there.", out
    assert gate.findings("Would you like me to search the web for rents? Rents keep rising.") == "Rents keep rising."


# --- F154: a used-up free tier is said as such ------------------------------------------------------------------------
async def test_f154_a_free_limit_on_a_recheck_says_free_tier_limit_never_busy(api: Any) -> None:
    from loguru import logger

    from app.api.ai_models import recheck_pending

    client, srv, _settings = api
    srv.reply = lambda request: (
        ok_reply(request)
        if request.method == "GET"
        else httpx.Response(429, json={"error": {"message": "You exceeded your current quota", "status": QUOTA}})
    )
    client.post("/api/settings/ai-models/add", json={"preset": "gemini", "api_key": GEMINI_KEY})
    logged: list[str] = []
    sink = logger.add(lambda m: logged.append(str(m)), level="INFO")
    try:
        await recheck_pending(client.app)
    finally:
        logger.remove(sink)
    row = client.get("/api/settings/ai-models").json()["rows"][0]
    assert row["status_text"].startswith("Free-tier limit reached"), row["status_text"]
    assert row["status_text"] in ("Free-tier limit reached · until the provider resets it",) or re.match(
        r"Free-tier limit reached · back at \d\d:\d\d$", row["status_text"]
    )
    assert "busy" not in row["status_text"].lower()
    recheck = [m for m in logged if "re-check" in m]
    assert recheck and not any("busy" in m for m in recheck), recheck
    assert any("Free-tier limit reached" in m for m in recheck), recheck


def test_f154_free_limit_text() -> None:
    from app.api.ai_models import free_limit_text, limit_text

    assert free_limit_text(None) == "Free-tier limit reached · until the provider resets it"
    assert re.match(r"^Free-tier limit reached · back at \d\d:\d\d$", free_limit_text(1_800_000_000.0))
    assert limit_text("quota", 1_800_000_000.0, reset_known=False) == free_limit_text(None)
    assert limit_text("rate_limit", 1_800_000_000.0).startswith("Rate limited · back at ")


_ = (Artifact, EventBus)  # imported for the fixtures' modules
