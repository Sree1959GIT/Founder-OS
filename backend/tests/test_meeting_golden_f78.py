"""Golden conversations G22-G27 (MEETING_SPEC §11.14-11.19, founder re-test 5 Dec afternoon), team approval ON.

Each test drives the real voice session against the real conversation manager and orchestrator, under both approval
policies, and ends with the G12 check (no line twice in a row, every line in its speaker's own voice). The founder's
exact phrases are used where the re-test named them.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.agents.events import Artifact, Citation
from app.agents.runtime import AgentResult
from app.conversation import agree as meet
from app.conversation.floor import FloorState
from app.llm.costs import CostLedger
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from app.voice.session import MODEL_LOCAL
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import floor_to, golden, meeting, no_loops, responder, said_after, say, says, texts
from tests.test_meeting_golden11 import agreed, slow
from tests.test_voice_round2 import wait_for

finance = finance_fixture
POLICIES = ["always", "cloud_only"]
TEAM_TURN = "That's fine"


def seats_of(wire: Any) -> list[list[str] | None]:
    """What the screen was told about the seats, turn by turn (§11.15: from the floor's roster)."""
    return [m["outcome"].get("seats") for m in wire.of("turn")]


def lane_seats(manager: Any) -> list[list[str] | None]:
    return [e.data.get("seats") for e in manager.bus.history() if "seats" in e.data]


# --- G22 the greeting comes before the model notice -------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g22_greeting_by_name_then_the_model_notice(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await session.control({"type": "greet", "hour": 15, "place": "home"})
        await said_after(wire, 0, lambda t: t.startswith("Would you like to meet the team"), 10)
        lines = texts(wire)
        # her first line greets the owner by name; F155 (fix round 8): the model is named inside the greeting itself
        assert lines[0] == f"Good afternoon, Sreedhar. {MODEL_LOCAL}"
        assert lines[1] == "Would you like to meet the team, or shall we get started on a decision?"
        assert {who for who, _ in says(wire)[:2]} == {HOST}
        await say(session, "What is our runway?")
        await wait_for(lambda: len(texts(wire)) > 2, 15)
        assert sum(t.count(MODEL_LOCAL) for t in texts(wire)) == 1  # once per session
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g22_f130_the_reply_to_the_owners_first_turn_comes_first(finance: Any, policy: str) -> None:
    """§11.38 (F130, replaces the F78 rule for a first line that answers the owner): never "Hello." and the model
    notice as the reply to the owner's question. The reply comes first; the notice follows it once."""
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "I want to talk to Market Scout")
        await said_after(wire, 0, lambda t: t == MODEL_LOCAL, 10)
        lines = texts(wire)
        assert lines[0].startswith(boardroom.hand_over_to("market_scout"))
        assert lines[1] == MODEL_LOCAL and not any(t.startswith("Hello") for t in lines)
        no_loops(wire, voices)
    finally:
        await session.close()


def test_g22_the_paid_notice_follows_the_greeting(finance: Any) -> None:
    session, _wire, manager, _voices = golden(finance)
    router = manager.orchestrator.router
    router.cloud = FakeProvider(name="groq", model="llama", is_cloud=True)
    router.cloud_allowed = True
    item = session._greeting_first(  # the greeting line as `_greet` queues it
        __import__("app.voice.session", fromlist=["_Say"])._Say(
            "conversation", "Welcome to the boardroom, Sreedhar. What shall we look at?", None, None, 0
        )
    )
    # F155 (fix round 8): the model is named inside the greeting itself, one line
    assert [s.text for s in item] == [
        "Welcome to the boardroom, Sreedhar. I'm using your Groq key, which is paid. You can switch to local in "
        "Settings.",
        "What shall we look at?",
    ]


# --- G23 the team stays seated; "bring the others back" -------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
async def test_g23_the_team_stays_seated_through_one_to_one_presentation_and_hand_over(
    finance: Any, policy: str
) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: bool(floor.seats()), 15)
        team = floor.seats()
        assert team and len(team) >= 3
        agreed_turn = next(m for m in wire.of("turn") if m["text"] == TEAM_TURN)
        assert agreed_turn["outcome"]["seats"] == team  # seated from the moment the team is agreed
        # The presentation: every lane event says the same seats, whoever is speaking.
        await said_after(wire, 0, lambda t: t == "Librarian, what do we know?", 60)
        assert all(s == team for s in lane_seats(manager)[-5:])
        # One-to-one (the owner taps a face): the others stay seated.
        await session.control({"type": "talk_to", "agent": "librarian"})
        await floor_to(wire, 0, "librarian", 15)
        assert seats_of(wire)[-1] == team
        mark = len(texts(wire))
        await say(session, "What did we decide last time?")
        await wait_for(lambda: any(w == "librarian" for w, _ in says(wire)[mark:]), 15)
        assert floor.seats() == team and floor.state is FloorState.AGENT
        # A hand-over, in the founder's words: still everyone at the table.
        await say(session, "I want to talk to Devil's Advocate")
        # B1e item 1: with the owner's question pending he answers it at the table (no hand-over line)
        await wait_for(lambda: floor.talking_to == "devils_advocate", 15)
        assert seats_of(wire)[-1] == team
        # The owner removes a member: the only way (besides close) that seats change.
        await say(session, "Drop Market Scout")
        await wait_for(lambda: "market_scout" not in (floor.seats() or ["market_scout"]), 10)
        assert seats_of(wire)[-1] == [a for a in team if a != "market_scout"]
        # The founder's phrase brings everyone back, with no re-introductions.
        mark = len(texts(wire))
        await say(session, "I want other members in the board room")
        await said_after(wire, mark, lambda t: t == boardroom.BACK_AT_TABLE, 10)
        assert floor.seats() == team and seats_of(wire)[-1] == team
        assert not any(m.get("intro") for m in wire.of("say")[mark:]), [
            (m.get("speaker"), m["text"][:40]) for m in wire.of("say")[mark:] if m.get("intro")
        ]
        assert floor.talking_to is None  # the one-to-one is over: everyone is in the conversation
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize(
    "said",
    [
        "Bring the others back",
        "I want the other members here",
        "Get the entire team in",
        "I want other members in the board room",
        "Can you bring everyone back?",
    ],
)
async def test_g23_each_bring_back_phrase_restores_the_table(finance: Any, said: str) -> None:
    session, wire, manager, _voices = golden(finance, "cloud_only")
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await agreed(session, wire)
        floor = manager.session(session.session_id).floor
        await wait_for(lambda: bool(floor.seats()), 15)
        team = floor.seats()
        assert team
        floor.remove_member(team[0])
        floor.remove_member(team[1])
        mark = len(texts(wire))
        outcome = await manager.turn(session.session_id, said)
        assert outcome.reply == boardroom.BACK_AT_TABLE and outcome.seats == team
        assert not any(m.get("intro") for m in wire.of("say")[mark:])
    finally:
        await session.close()


def test_g23_outside_a_meeting_the_screen_shows_the_full_roster(finance: Any) -> None:
    _session, _wire, manager, _voices = golden(finance)
    floor = manager.session("s").floor
    assert floor.seats() is None  # no meeting: the boardroom shows the full roster
    floor.seat_team(["librarian", "financial_analyst"])
    floor.open_round("run", "Dubai", "quick")
    floor.talk_to("librarian")
    assert floor.seats() == ["librarian", "financial_analyst"]  # the speaker never decides the seats
    floor.remove_member("librarian")
    floor.remove_member("financial_analyst")
    assert floor.seats() == []  # every member dropped: still a meeting, with an empty table (never the full roster)
    assert floor.add_member("market_scout") and floor.seats() == ["market_scout"]
    assert floor.restore() == ["librarian", "financial_analyst"]
    floor.closed()
    assert floor.seats() is None  # on close the team leaves; the full roster shows again


# --- G24 the hand-over acknowledgement, every phrasing, from a one-to-one ---------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize(
    ("said", "question"),
    [
        ("I want to talk to Devil's Advocate", False),
        ("Can I speak to Devil's Advocate?", False),
        ("Let me ask Devil's Advocate what worries him about it", True),
        ("Devil's Advocate, what worries you about it?", True),
    ],
)
async def test_g24_hand_over_acknowledgement_from_a_one_to_one(
    finance: Any, policy: str, said: str, question: bool
) -> None:
    session, wire, manager, voices = golden(finance, policy)
    slow(manager, "Market Scout", 2.0)  # Market Scout is still preparing her answer when the owner turns away
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "I want to talk to Market Scout")
        await said_after(wire, 0, lambda t: t == meet.talk_opening("market_scout"), 10)
        await say(session, "Who are our rivals there?")
        await asyncio.sleep(0.2)
        mark = len(texts(wire))
        asked = asyncio.get_running_loop().time()
        await say(session, said)
        # B3 0.3: in the boardroom an agent who is not seated joins through the B2 hand-in, never "Sure, I'll hand
        # over to <role>."
        await said_after(wire, mark, lambda t: t.endswith("is joining us."), 3)
        took = asyncio.get_running_loop().time() - asked
        assert took < 1.5, took  # within about a second
        assert boardroom.hand_over_to("devils_advocate") not in texts(wire)[mark:]
        at = next(i for i, t in enumerate(texts(wire)[mark:]) if t.endswith("is joining us."))
        assert says(wire)[mark + at][0] == HOST  # the Advisor's line
        await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 15)
        await asyncio.sleep(2.5)  # long enough for Market Scout's answer to have been ready
        after = says(wire)[mark:]
        assert not any(w == "market_scout" for w, _ in after)  # never the previous agent
        assert manager.session(session.session_id).floor.talking_to == "devils_advocate"
        if question:
            assert any(w == "devils_advocate" and t != meet.talk_opening("devils_advocate") for w, t in after)
        no_loops(wire, voices)
    finally:
        await session.close()


@pytest.mark.parametrize("policy", POLICIES)
async def test_g24_hand_over_during_the_meeting_by_face_and_by_words(finance: Any, policy: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await session.control({"type": "talk_to", "agent": "market_scout"})
        await floor_to(wire, 0, "market_scout", 10)
        mark = len(texts(wire))
        await say(session, "Can I speak to the Librarian?")
        await floor_to(wire, mark, "librarian", 3)
        assert manager.session(session.session_id).floor.talking_to == "librarian"
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G25 the estimate is spoken -------------------------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("routed", [False, True])
async def test_g25_the_estimate_is_said_after_lets_take_this_to_the_boardroom(
    finance: Any, policy: str, routed: bool, tmp_path: Any
) -> None:
    session, wire, manager, voices = golden(finance, policy)
    router = manager.orchestrator.router
    paid = FakeProvider(default=responder, name="groq", model="paid-model", is_cloud=True)
    router.ledger = CostLedger(tmp_path / "calls.jsonl", prices={"paid-model": (0.59, 0.79)})
    manager.orchestrator.currency_rate = lambda: ("INR", 85.0)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await say(session, "Should we open an office in Dubai?")
        await said_after(wire, 0, lambda t: t.endswith("Want a deeper look? I can have the team work on it."), 15)
        await say(session, "Yes")
        await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        # The key is added after the team was planned (or only one agent is routed to the cloud): the plan's own
        # placement says local, and the estimate must still be said.
        router.cloud_allowed = True
        if routed:
            router.routes = {"market_scout": paid}
        else:
            router.cloud = paid
        mark = len(texts(wire))
        await say(session, TEAM_TURN)
        await said_after(wire, mark, lambda t: "This should cost about ₹" in t, 15)
        line = next(t for t in texts(wire)[mark:] if "This should cost about ₹" in t)
        assert line.startswith(meet.TO_BOARDROOM)  # right after "Let's go to the boardroom."
        assert "\u2013" in line  # a range
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G26 the presenter card -----------------------------------------------------------------------------------------
def _metric_agent() -> AgentResult:
    data = {
        "metric": "runway",
        "label": "Runway",
        "value": 14.3,
        "unit": "months",
        "as_of": "2026-10-31",
        "lineage": {
            "metric": "runway",
            "sql": [],
            "source_files": ["ledger.csv"],
            "source_rows": [],
            "formula": "",
            "period": "2026-08..2026-10",
        },
    }
    return AgentResult(
        agent_id="fa",
        type="financial_analyst",
        name="Financial Analyst",
        brief="",
        text="We can afford a small office if local rents stay flat. Our cash position is steady this quarter.",
        artifacts=[Artifact(id="a1", kind="metric_card", title="Runway", agent_id="fa", data=data)],
        citations=[Citation(path="vault/notes/rent.md", heading="Dubai rents", chunk_id="1")],
    )


def test_g26_the_card_holds_the_engines_figures_its_source_and_three_points() -> None:
    card = boardroom.presenter_card(_metric_agent())
    assert card is not None
    assert card["figures"] == [{"label": "Runway", "value": 14.3, "unit": "months", "as_of": "2026-10-31"}]
    assert card["source"] == "ledger.csv (2026-08..2026-10) · Dubai rents"
    # §11.34 (F109): a small slide. F158 (fix round 8): the headline is the key figure and every point is a whole
    # sentence of the agent's own, never a note with words dropped and never cut with "…".
    assert card["headline"] == "Runway: 14.3 months"
    assert card["key"] == card["figures"][0]
    assert card["points"] == [
        "We can afford a small office if local rents stay flat.",
        "Our cash position is steady this quarter.",
    ]
    assert card["speaker"] == "financial_analyst"


@pytest.mark.parametrize("policy", POLICIES)
async def test_g26_each_finding_carries_its_speakers_card_timed_with_the_voice(finance: Any, policy: str) -> None:
    session, wire, _manager, voices = golden(finance, policy)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        cards = [m for m in wire.of("say") if m.get("card")]
        # F158 (fix round 8): a card shows the presenter's figures and the whole sentences it does not say aloud; an
        # agent whose every sentence is said has no card to read along
        assert len(cards) >= 1
        for m in cards:
            assert m["card"]["speaker"] == m["speaker"] != HOST  # beside the face that is speaking
            assert "starts_in_ms" in m  # shown when the line is heard, faded when it ends (client)
            assert m["card"]["headline"] and len(m["card"]["points"]) <= 5
            # F158 (fix round 8): whole sentences (or a figure line), never cut with "…"
            assert not any(p.endswith(("\u2026", "...")) for p in m["card"]["points"])
            # F165 (fix round 9, §11.41): the card stays; a line is never read out word for word
            assert not boardroom.reads_card(m["text"], m["card"]), (
                m["text"],
                m["card"]["headline"],
                m["card"]["points"],
            )
        assert not any(m.get("card") for m in wire.of("say") if m.get("speaker") == HOST)
        no_loops(wire, voices)
    finally:
        await session.close()


# --- G27 leaving during the closing question ----------------------------------------------------------------------
@pytest.mark.parametrize("policy", POLICIES)
@pytest.mark.parametrize("how", ["left", "something_else"])
async def test_g27_leave_during_the_closing_question_then_continue(finance: Any, policy: str, how: str) -> None:
    session, wire, manager, voices = golden(finance, policy)
    session.config.close_remind_s = 0.4
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        await say(session, "Close the meeting")
        await said_after(wire, 0, lambda t: t.endswith(boardroom.CLOSE_ASK), 15)
        mark = len(texts(wire))
        if how == "left":
            await session.control({"type": "left_boardroom"})
            await wait_for(lambda: any(m["outcome"].get("meeting") == "kept" for m in wire.of("turn")), 5)
        else:
            await say(session, "What is our runway?")
            await wait_for(lambda: any(m["text"] == "What is our runway?" for m in wire.of("turn")), 10)
            turn = next(m for m in wire.of("turn") if m["text"] == "What is our runway?")
            assert turn["outcome"]["meeting"] == "kept"
        floor = manager.session(session.session_id).floor
        assert floor.state is FloorState.CLOSED and floor.seats() is None
        assert manager.kept_meeting is not None  # kept open automatically, no memo
        await asyncio.sleep(1.0)
        after = texts(wire)[mark:]
        assert boardroom.THANKS not in after and boardroom.CLOSE_REMIND not in after  # it completed quietly
        assert not any("memo" in t.lower() for t in after)
        asked = manager.session(session.session_id).asked
        assert asked is None or asked.kind != "close_next"  # nothing waits on return
        # Return: Continue the meeting starts normally.
        mark = len(texts(wire))
        await say(session, "Continue the meeting")
        await said_after(wire, mark, lambda t: t.startswith(boardroom.WELCOME_BACK), 15)
        assert floor.seats()  # the same team re-seated
        no_loops(wire, voices)
    finally:
        await session.close()


async def test_g27_leaving_outside_the_closing_question_changes_nothing(finance: Any) -> None:
    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await meeting(session, wire)
        assert manager.left_meeting(session.session_id) is None
        assert manager.session(session.session_id).floor.in_meeting
    finally:
        await session.close()
