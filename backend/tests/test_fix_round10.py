"""Fix round 10 on PR #22 (founder test 10 Dec 07:23-07:35 IST on 32e5184): F168, F169, F170, F172 and F171. Fake
providers and fake keys only. Quoted texts are the founder's, exact.

Each test failed on 32e5184 (the head before this round) and passes now; see HANDOVER "Fix round 10".
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.runtime import AgentResult
from app.conversation import gate
from app.voice import boardroom
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, said_after, texts

finance = finance_fixture

# --- F170 tables, F172 stray markers and inline source notes -------------------------------------------------------
# Regulatory & Tax's markdown table (10 Dec): the card showed "| Your finance team (payroll data) and HR lead." and
# "| | 2 | Ongoing compliance & accounting fees ...".
TAX_TABLE = (
    "Here is what the Dubai office adds in tax and licences.\n\n"
    "| | # | Cost item | Who can confirm |\n"
    "|---|---|---|---|\n"
    "| | 1 | Trade licence and visa costs. | Your finance team (payroll data) and HR lead. |\n"
    "| | 2 | Ongoing compliance & accounting fees each year. | Your accountant. |\n"
)
# Devil's Advocate's mitigation (10 Dec).
DA_MITIGATION = (
    "Run a three-month pilot before you sign a lease. "
    "*(source: Financial Analyst \u2013 runway reduction; Librarian \u2013 kill criterion)"
)
F170_TEXT = f"{TAX_TABLE}\n{DA_MITIGATION}"


def _person(kind: str, name: str, text: str, **extra: Any) -> Any:
    return SimpleNamespace(
        type=kind, name=name, status="done", text=text, summary=text, figures=[], citations=[], facts=[], **extra
    )


def _no_markup(out: str, where: str) -> None:
    assert "|" not in out, (where, out)
    assert "*" not in out, (where, out)
    assert "source:" not in out.lower(), (where, out)
    assert "---" not in out, (where, out)


def test_f170_a_table_becomes_one_whole_sentence_per_row() -> None:
    out = gate.findings(TAX_TABLE)
    assert "|" not in out, out
    rows = [line for line in out.split("\n") if "confirm" in line]
    assert len(rows) == 2, out
    assert rows[0] == (
        "Trade licence and visa costs — who can confirm: your finance team (payroll data) and HR lead."
    ), rows
    assert rows[1].startswith("Ongoing compliance & accounting fees each year"), rows
    assert all(r.endswith(".") for r in rows)


def test_f172_stray_markers_and_inline_source_notes_are_stripped() -> None:
    assert gate.findings(DA_MITIGATION) == "Run a three-month pilot before you sign a lease."
    assert gate.line("The pilot **must** have a kill criterion *(sources: Librarian)*.") == (
        "The pilot must have a kill criterion."
    )


async def test_f170_f172_every_renderer(finance: Any) -> None:
    """Speech, Home narration, presenter card, findings panel, memo and meeting record: no pipe, no stray "*", no
    inline "(source: …)"."""
    from app.agents.specialists import MemoDraft, render_body

    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session._say("conversation", F170_TEXT, None, None)
        await said_after(wire, 0, lambda t: "pilot" in t, 10)
        _no_markup(" ".join(texts(wire)), "speech")
        state = manager.session(session.session_id)
        before = len(manager.bus.history())
        manager._say(state, F170_TEXT)
        seen = [str(e.data.get("text")) for e in manager.bus.history()[before:] if e.type == "narration"]
        assert seen, "no narration"
        _no_markup(seen[-1], "narration")
    finally:
        await session.close()
    for kind, name in (("regulatory_tax", "Regulatory & Tax"), ("devils_advocate", "Devil's Advocate")):
        agent = _person(kind, name, F170_TEXT, artifacts=[])
        card = boardroom.presenter_card(agent)
        assert card is not None, "card missing"
        _no_markup(" ".join([card["headline"], *card["points"]]), "card")
        assert all(p.endswith((".", "!")) for p in card["points"]), card
        _no_markup(" ".join(boardroom.statements(agent)), "statements")
    result = AgentResult(agent_id="a1", type="regulatory_tax", name="Regulatory & Tax", brief="", text=F170_TEXT)
    _no_markup(result.model_dump()["text"], "findings panel")
    upstream = [AgentResult(agent_id="a2", type="regulatory_tax", name="Regulatory & Tax", brief="",
                            text=F170_TEXT, verified=True)]  # fmt: skip
    body = render_body(MemoDraft(title="Dubai office", decision="Open a pilot.", context=F170_TEXT), upstream)
    memo = body.split("## Decision", 1)[1].replace("**Regulatory & Tax:**", "")  # the memo's own label is markdown
    _no_markup(memo, "memo")


# --- F168: next steps after the time-box question --------------------------------------------------------------------
TIME_ASK = "We're near our time. Shall we move to options, or keep deliberating?"


async def _timed_meeting(finance: Any) -> tuple[Any, Any, Any, Any]:
    """Mid-findings, the owner talked to Devil's Advocate ("Continue"), and she asked the time-box question."""
    from app.conversation.manager import Asked
    from tests.test_fix_round4 import _mid_findings

    session, wire, manager, _voices = await _mid_findings("always", finance)
    state = manager.session(session.session_id)
    await manager.turn(session.session_id, "I want to talk to Devil's Advocate")
    await manager.turn(session.session_id, "Continue")
    state.asked = Asked(kind="time", ref=state.floor.meeting)
    state.floor.time_offered = True
    return session, wire, manager, state


def test_f168_the_time_ask_is_the_founders() -> None:
    from app.conversation.floor import TIME_OFFER

    assert TIME_OFFER == TIME_ASK


@pytest.mark.parametrize(
    "said",
    [
        "Yeah. Let's look at the next steps.",
        "Can we move to the next step?",
        "Yeah.",
        "Let's move on.",
        "Let's look at the options.",
    ],
)
async def test_f168_next_steps_after_the_time_ask_give_the_options_and_recommendation(finance: Any, said: str) -> None:
    from app.voice.boardroom import DECIDE_ASK

    session, _wire, manager, state = await _timed_meeting(finance)
    try:
        outcome = await manager.turn(session.session_id, said)
        assert outcome.reply.startswith("The options."), outcome.reply
        assert "My recommendation is" in outcome.reply and outcome.reply.endswith(DECIDE_ASK), outcome.reply
        assert outcome.talking_to == "advisor" and state.floor.talking_to is None
        assert "boardroom" not in outcome.reply.lower()
    finally:
        await session.close()


async def test_f168_next_step_in_a_meeting_without_the_time_ask(finance: Any) -> None:
    """ "Can we move to the next step?" got "Let's head to the boardroom." while already in the boardroom."""
    session, _wire, manager, state = await _timed_meeting(finance)
    try:
        state.asked = None
        outcome = await manager.turn(session.session_id, "Can we move to the next step?")
        assert outcome.reply.startswith("The options."), outcome.reply
        assert "boardroom" not in outcome.reply.lower()
    finally:
        await session.close()


async def test_f168_voice_every_owner_turn_gets_an_answer_and_no_boardroom_move(finance: Any) -> None:
    from app.voice.boardroom import DECIDE_ASK
    from tests.test_meeting_golden import say
    from tests.test_voice_round2 import wait_for

    session, wire, _manager, _state = await _timed_meeting(finance)
    try:
        mark = len(texts(wire))
        await say(session, "Yeah. Let's look at the next steps.")
        await wait_for(lambda: DECIDE_ASK in texts(wire)[mark:], 30)
        after = texts(wire)[mark:]
        assert any(t.startswith("The options") for t in after), after
        assert any("My recommendation is" in t for t in after), after
        mark = len(texts(wire))
        await say(session, "Can we move to the next step?")
        await wait_for(lambda: len(texts(wire)) > mark, 15)
        assert not any("boardroom" in t.lower() and "now" not in t.lower() for t in texts(wire)[mark:])
        await said_after(wire, mark, lambda t: t.startswith("Those are the options"), 15)  # an answer, not a repeat
        assert not any(t.startswith("The options") for t in texts(wire)[mark:])
    finally:
        await session.close()


async def test_f168_she_never_says_head_to_the_boardroom_when_the_meeting_is_open(finance: Any) -> None:
    from tests.test_fix_round4 import _mid_findings
    from tests.test_voice_round2 import wait_for

    session, wire, _manager, _voices = await _mid_findings("always", finance)
    try:
        assert session.place == "boardroom"
        await wait_for(lambda: session._owner_asked is not None, 30)  # the concur question is out
        session._owner_asked = None  # (the owner answered it)
        mark = len(texts(wire))
        await session._say("conversation", "The team is all here. Let's head to the boardroom.", None, None)
        await said_after(wire, mark, lambda t: "team is all here" in t, 15)
        assert not any("head to the boardroom" in t for t in texts(wire)[mark:]), texts(wire)[mark:]
    finally:
        await session.close()


# --- F169: writing the memo adds only the Memo Writer -----------------------------------------------------------------
async def test_f169_prepare_the_memo_seats_the_agreed_team_and_the_memo_writer(finance: Any) -> None:
    """10 Dec: at "Yeah. Prepare the memo." every agent in the catalogue was seated (Prioritiser, Perspective Lens,
    People & Ops, Revenue & Customer were never in the meeting)."""
    from tests.test_meeting_golden import meeting, say

    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        agreed = list(manager.session(session.session_id).floor.seats() or [])
        assert agreed and "prioritiser" not in agreed
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: boardroom.CLOSE_ASK in t, 30)
        mark, events = len(wire.messages), len(manager.bus.history())
        await say(session, "Yeah. Prepare the memo.")
        await said_after(wire, 0, lambda t: "Thank you, everyone" in t, 60)
        await asyncio.sleep(0.5)
        allowed = {*agreed, "memo_writer"}
        outcomes = [m["outcome"] for m in wire.messages[mark:] if isinstance(m.get("outcome"), dict)]
        assert outcomes, "no outcome"
        for outcome in outcomes:
            assert outcome.get("seats") is not None, "seats left out: the screen shows every agent"
            assert set(outcome["seats"]) <= allowed, outcome["seats"]
            assert "memo_writer" in outcome["seats"]
        for event in manager.bus.history()[events:]:
            seats = event.data.get("seats") if event.data else None
            if "seats" in (event.data or {}):
                assert seats is not None and set(seats) <= allowed, (event.type, seats)
        joined = [e.data.get("type") for e in manager.bus.history()[events:] if e.type == "agent.spawned"]
        assert set(t for t in joined if t) <= allowed | {"verifier", "planner"}, joined
    finally:
        await session.close()


# --- F171: Gemini 3 thought signatures --------------------------------------------------------------------------------
MISSING_SIGNATURE = "Function call is missing a thought_signature in functionCall parts"


class StrictGemini:
    """A fake Gemini 3: it signs each functionCall it makes and refuses (HTTP 400, the founder's message) a request
    whose model turn replays a function call without a thought signature, or with a signature other than its own."""

    def __init__(self, calls: list[dict[str, Any]], answer: str) -> None:
        self.calls, self.answer = list(calls), answer
        self.issued: dict[str, str] = {}
        self.bodies: list[dict[str, Any]] = []
        self.refused = 0

    def __call__(self, request: Any) -> Any:
        import json

        import httpx

        body = json.loads(request.content)
        self.bodies.append(body)
        for content in body.get("contents", []):
            if content.get("role") != "model":
                continue
            first = next((p for p in content["parts"] if "functionCall" in p), None)
            if first is None:
                continue
            key = json.dumps(first["functionCall"], sort_keys=True)
            signature = first.get("thoughtSignature")
            if not signature or (key in self.issued and signature != self.issued[key]):
                self.refused += 1
                error = {"error": {"code": 400, "message": MISSING_SIGNATURE, "status": "INVALID_ARGUMENT"}}
                return httpx.Response(400, json=error)
        if self.calls and body.get("tools"):
            call = self.calls.pop(0)
            signature = f"sig-{len(self.issued) + 1}"
            self.issued[json.dumps(call, sort_keys=True)] = signature
            part = {"functionCall": call, "thoughtSignature": signature}
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": self.answer}]}}]})


def _gemini(fake: StrictGemini) -> Any:
    import httpx

    from app.llm.cloud import GeminiProvider

    return GeminiProvider("fake-gemini-key", "gemini-3-flash", transport=httpx.MockTransport(fake))


async def test_f171_gemini_gets_its_own_signature_back() -> None:
    from app.llm.base import Message, ToolSpec

    fake = StrictGemini([{"name": "get_metric", "args": {"name": "runway"}}], "Runway is fine.")
    provider = _gemini(fake)
    tools = [ToolSpec(name="get_metric", description="d", parameters={"type": "object"})]
    first = await provider.complete([Message.user("What's our runway?")], tools=tools)
    call = first.tool_calls[0]
    assert call.signature == "sig-1"
    history = [Message.user("What's our runway?"), Message.assistant("", [call]), Message.tool(call, "10.65")]
    second = await provider.complete(history, tools=tools)
    assert second.text == "Runway is fine."
    replayed = fake.bodies[-1]["contents"][1]["parts"][0]
    assert replayed["thoughtSignature"] == "sig-1"


async def test_f171_a_call_gemini_did_not_make_is_accepted() -> None:
    """The app runs some tools before the model's first turn (the Librarian's vault search); another model may have
    made a call before a switch. Neither has a Gemini signature: on 32e5184 every such request got HTTP 400."""
    from app.llm.base import Message, ToolCall, ToolSpec

    fake = StrictGemini([], "Nothing in the notes on Dubai.")
    provider = _gemini(fake)
    call = ToolCall(name="search_vault", arguments={"query": "Dubai"})
    history = [Message.user("Dubai?"), Message.assistant("", [call]), Message.tool(call, "[]")]
    tools = [ToolSpec(name="search_vault", description="d", parameters={"type": "object"})]
    completion = await provider.complete(history, tools=tools)
    assert completion.text == "Nothing in the notes on Dubai."
    completion = await provider.complete(history)  # the last step has no tools, and still replays the call
    assert completion.text == "Nothing in the notes on Dubai."


async def test_f171_an_agent_loop_on_gemini_with_tools(finance: Any, tmp_path: Any) -> None:
    """The Librarian on Gemini: the app's own vault search first, then Gemini's own tool call, then its answer."""
    from app.agents.events import EventBus
    from app.agents.runtime import AgentRunner
    from app.agents.tools import ToolContext
    from app.llm.router import LLMRouter
    from tests.test_agents import FakeVault, inst

    fake = StrictGemini([{"name": "search_vault", "args": {"query": "Dubai office"}}], "Nothing in the notes yet.")
    vault = FakeVault(tmp_path / "vault")
    runner = AgentRunner(
        LLMRouter(_gemini(fake)), EventBus(), "run_f171", lambda aid: ToolContext(finance, vault, aid), max_steps=3
    )
    result = await runner.run(inst("librarian", "What do our notes say about Dubai?"), "What do our notes say?")
    assert result.status == "done", (result.status, result.text)
    assert MISSING_SIGNATURE not in (result.text or "")
    assert len(fake.bodies) >= 2 and len(fake.issued) == 1 and fake.refused == 0, fake.refused
