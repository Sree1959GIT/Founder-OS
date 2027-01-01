"""Fix round 11 on PR #22 (founder test 10 Dec ~11:00-11:15 IST on 18cd4bb, voice hands-free, Groq): F169, F173,
F174, F175, F176, F177, F178 and F179. Fake providers and fake keys only. Quoted texts are the founder's, exact.

Each item is tested through the voice path (a fake recogniser hears the words: `VoiceSession._utterance`) as well as
the typed path (`ConversationManager.turn`). Each test failed on 18cd4bb (the head before this round), except the
guards named in HANDOVER "Fix round 11", and passes now.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any

import numpy as np
import pytest

from app.conversation.intent import IntentRouter
from app.llm.fake import FakeProvider
from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import golden, meeting, says, texts
from tests.test_voice_round2 import wait_for

finance = finance_fixture

HAND_OVER = "Sure, I'll hand over to"
INTRO = "Advocate here."  # "Devil's Advocate here. …": its opening line (B3-fix item 6: no longer a question)


# --- helpers --------------------------------------------------------------------------------------------------------
async def spoken(session: Any, text: str) -> None:
    """The owner says `text`: the fake recogniser hears it from a second of clear speech (the voice path)."""
    session.stt.script = [text]
    await session._utterance(np.full(16000, 0.1, dtype=np.float32), session.clock(), 1000.0, paused=False)


async def settled(wire: Any, session: Any, quiet_s: float = 0.6, limit_s: float = 30.0) -> None:
    """Waits until nothing new has come over the socket for `quiet_s` and the voice is silent."""
    loop = asyncio.get_running_loop()
    end = loop.time() + limit_s
    count, since = len(wire.messages), loop.time()
    while loop.time() < end:
        await asyncio.sleep(0.05)
        if len(wire.messages) != count:
            count, since = len(wire.messages), loop.time()
        elif loop.time() - since >= quiet_s and not session.speaking():
            return


async def hands_served(session: Any, limit_s: float = 30.0) -> None:
    """B4-fix6 D2: waits until every raised hand has been given the floor and heard to its end: none is up, none is
    about to go up (reports of the findings round still held), and nothing is being said. He speaks into a round
    otherwise (a slow machine), and what he cut comes again."""

    def over() -> bool:
        reports = any(s.kind in ("report", "challenge") and s.speaker != "advisor" for s in session._agenda_held)
        task = session._hands_task
        up = session.manager.session(session.session_id).floor.hands
        return not up and not reports and (task is None or task.done()) and not session._busy()

    for _ in range(int(limit_s * 50)):
        if over():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the raised hands were not all served")


def outcomes(wire: Any, start: int = 0) -> list[dict[str, Any]]:
    return [m["outcome"] for m in wire.messages[start:] if isinstance(m, dict) and isinstance(m.get("outcome"), dict)]


def _owner_turn(messages: list[Any]) -> str:
    user = str(messages[-1].content) if messages else ""
    return user.split("## The owner just said\n", 1)[-1].split("\n\nReturn the JSON", 1)[0].strip()


def eager_router(agent: str, chat_on: tuple[str, ...] = ()) -> IntentRouter:
    """An understanding step like Groq's on 10 Dec: in a one-to-one with `agent` it reads every owner turn as "talk to
    <agent>", and a turn with one of `chat_on` in it as a chat the Advisor answers herself."""

    def answer(messages: list[Any], tools: Any, schema: Any) -> str:
        said = _owner_turn(messages).lower()
        if any(word in said for word in chat_on):
            return json.dumps({"action": "chat", "reply": "Licences in Dubai depend on the free zone.",
                               "confidence": 0.9})  # fmt: skip
        return json.dumps({"action": "talk_to", "agent": agent, "reply": "", "confidence": 0.9})

    return IntentRouter(lambda: FakeProvider(default=answer), timeout_s=2.0)


async def at_the_table(finance: Any, **options: Any) -> tuple[Any, Any, Any, Any]:
    """A golden meeting whose agenda has been heard (options given, "Would you like to decide, ask more, or park
    it?" asked)."""
    session, wire, manager, voices = golden(finance, **options)
    await session.start()
    await asyncio.sleep(0.05)
    await meeting(session, wire)
    await settled(wire, session)
    return session, wire, manager, voices


async def time_asked(finance: Any) -> tuple[Any, Any, Any, Any]:
    """The agenda heard, the owner talking to Devil's Advocate by voice, and after its answer she asks "We're near
    our time. Shall we move to options, or keep deliberating?" (a short time box, as the simulator sets it)."""
    from app.conversation.floor import TIME_OFFER

    session, wire, manager, _voices = await at_the_table(finance)
    state = manager.session(session.session_id)
    state.floor.time_box_s = 0.01
    await spoken(session, "I want to speak to Devil's Advocate.")
    await settled(wire, session)
    mark = len(texts(wire))
    await spoken(session, "What worries you most?")
    await wait_for(lambda: TIME_OFFER in texts(wire)[mark:], 30)
    await settled(wire, session)
    return session, wire, manager, state


# --- F169: the memo's table is the agreed team and the Memo Writer, on every path ---------------------------------
NEVER = {"people_ops", "revenue_customer", "prioritiser", "perspective_lens"}


async def test_f169_voice_thats_it_for_now_then_prepare_the_memo(finance: Any) -> None:
    """10 Dec ~11:00 by voice: "That's it for now. We can close the meeting." then "Yeah. Prepare the memo.": 11
    seats. By rule (no model) the close phrase was not understood ("Sorry, I missed that.") and "Prepare the memo"
    then wrote the memo from the open meeting with every agent of the plan."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        agreed = list(manager.session(session.session_id).floor.seats() or [])
        assert agreed and not NEVER & set(agreed)
        mark = len(texts(wire))
        await spoken(session, "That's it for now. We can close the meeting.")
        await wait_for(lambda: any(boardroom.CLOSE_ASK in t for t in texts(wire)[mark:]), 30)
        start = len(wire.messages)
        await spoken(session, "Yeah. Prepare the memo.")
        await wait_for(lambda: any("Thank you, everyone" in t for t in texts(wire)[mark:]), 60)
        await asyncio.sleep(0.5)
        allowed = {*agreed, "memo_writer"}
        seen = outcomes(wire, start)
        assert seen, "no outcome"
        for outcome in seen:
            assert outcome.get("seats") is not None, "seats left out: the screen shows every agent"
            assert set(outcome["seats"]) <= allowed and "memo_writer" in outcome["seats"], outcome["seats"]
        for message in wire.messages[start:]:
            if isinstance(message, dict) and message.get("type") == "meet":
                assert set(message["team"]) <= allowed, message
        assert manager.session(session.session_id).floor.seats() == [*agreed, "memo_writer"]
    finally:
        await session.close()


async def test_f169_typed_prepare_the_memo_after_a_plain_close_keeps_the_table(finance: Any) -> None:
    """The meeting closed without the memo, then "Prepare the memo.": the table is the last meeting's roster (a
    member the owner added included) and the Memo Writer."""
    session, _wire, manager, _voices = await at_the_table(finance)
    try:
        sid = session.session_id
        state = manager.session(sid)
        await manager.turn(sid, "Can I get the Prioritiser for this meeting?")  # the owner adds a member
        table = list(state.floor.seats() or [])
        assert "prioritiser" in table
        state.floor.closed()  # the meeting closed without the memo
        outcome = await manager.turn(sid, "Prepare the memo.")
        assert outcome.seats == [*table, "memo_writer"], outcome.seats
        run = manager.orchestrator.runs[outcome.run_id]
        await wait_for(lambda: run.plan is not None, 15)
        assert {i.type for i in run.plan.team} <= {*table, "memo_writer"}
    finally:
        await session.close()


async def test_f169_typed_memo_in_the_open_meeting_keeps_the_table(finance: Any) -> None:
    session, _wire, manager, _voices = await at_the_table(finance)
    try:
        sid = session.session_id
        table = list(manager.session(sid).floor.seats() or [])
        outcome = await manager.turn(sid, "Yeah. Prepare the memo.")
        assert outcome.seats is not None and set(outcome.seats) <= {*table, "memo_writer"}, outcome.seats
        run = manager.orchestrator.runs[outcome.run_id]
        await wait_for(lambda: run.plan is not None, 15)
        assert {i.type for i in run.plan.team} <= {*table, "memo_writer"}, [i.type for i in run.plan.team]
    finally:
        await session.close()


# --- F173: the agent who has the floor answers; no hand-over line again ---------------------------------------------
LICENCES = "What are the specific licenses that we need to apply for?"


@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f173_a_question_to_the_agent_who_has_the_floor_gets_no_hand_over(finance: Any, path: str) -> None:
    """10 Dec ~11:00: already talking to Regulatory & Tax, the owner asked "What are the specific licenses that we
    need to apply for?" and heard "Sure, I'll hand over to Regulatory & Tax." again (the understanding step read it as
    a talk-to). Same when the turn names the agent again."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        sid = session.session_id
        await spoken(session, "I want to speak to Regulatory & Tax.")
        await settled(wire, session)
        assert manager.session(sid).floor.talking_to == "regulatory_tax"
        manager.router = eager_router("regulatory_tax")
        for ask in (LICENCES, "Regulatory & Tax, which licence is the cheapest?"):
            mark = len(says(wire))
            if path == "voice":
                await spoken(session, ask)
                await wait_for(lambda m=mark: any(w == "regulatory_tax" for w, _ in says(wire)[m:]), 30)
                await settled(wire, session)
                after = says(wire)[mark:]
                assert not any(t.startswith(HAND_OVER) or INTRO in t for _, t in after), after
                # B4-fix6 D2: once it has answered, she gives the floor to the raised hands: nothing of hers before that
                kinds = [m.get("kind") for m in wire.of("say")][mark:]
                answer = after[: next((i for i, k in enumerate(kinds) if k == "hand_give"), len(after))]
                assert answer and not any(w == HOST for w, _ in answer), after
            else:
                outcome = await manager.turn(sid, ask)
                assert HAND_OVER not in outcome.reply and outcome.talking_to == "regulatory_tax", outcome
                assert outcome.started_run and manager.orchestrator.runs[outcome.run_id].solo == "regulatory_tax"
    finally:
        await session.close()


# --- F174: never "go to the boardroom" in the boardroom with the meeting open ---------------------------------------
async def _seated_not_started(finance: Any) -> tuple[Any, Any, Any]:
    """In the boardroom, the team agreed and seated, the introductions under way: the agenda has not begun."""
    from tests.test_meeting_golden import DEEPER, said_after, say

    session, wire, manager, _voices = golden(finance)
    session.tts.ms_per_word = 150.0  # the introductions are still being heard
    await session.start()
    await asyncio.sleep(0.05)
    await say(session, "Should we open an office in Dubai?")
    await said_after(wire, 0, lambda t: t.endswith(DEEPER), 15)
    await say(session, "Yes")
    await said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
    manager.dev_team(30.0)  # B2b item 3: the team's research is slow, so the findings cannot begin during the test
    await say(session, "That's fine")
    await wait_for(lambda: bool(manager.session(session.session_id).floor.seats()), 15)
    await wait_for(lambda: session.place == "boardroom", 15)
    # G36: the agreement's own "Let's go to the boardroom." is said once, before anyone speaks to an agent (on a slow
    # runner it may still be queued: wait for it, so a test's mark comes after it)
    await wait_for(lambda: "Let's go to the boardroom." in texts(wire), 15)
    # the findings have not begun (B2b item 3: the Advisor's opening may already be heard right after the introductions,
    # while the team still works; on a slow runner it is)
    assert not any(t.endswith("what do we know?") for t in texts(wire)), texts(wire)
    return session, wire, manager


@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f174_a_hand_over_before_the_agenda_never_says_go_to_the_boardroom(finance: Any, path: str) -> None:
    """10 Dec ~11:00: in the open boardroom meeting each hand-over came with "Let's go to the boardroom" ("Sure, I'll
    hand over to Devil's Advocate…")."""
    session, wire, manager = await _seated_not_started(finance)
    try:
        mark = len(texts(wire))
        if path == "voice":
            await spoken(session, "I want to speak to Devil's Advocate.")
            # B3 0.3: in the boardroom no hand-over line; the agent itself speaks
            await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 30)
            await settled(wire, session)
        else:
            outcome = await manager.turn(session.session_id, "I want to speak to Devil's Advocate.")
            assert "boardroom" not in outcome.reply.lower(), outcome.reply
            assert outcome.go_to is None
            await settled(wire, session)
        assert not any("boardroom" in t.lower() for t in texts(wire)[mark:]), texts(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f174_naming_an_agent_at_the_closing_question_never_says_go_to_the_boardroom(
    finance: Any, path: str
) -> None:
    """At "memo or keep open?" the owner, still in the boardroom, turns to an agent: the meeting is kept open quietly
    and the hand-over said "Let's go to the boardroom; Devil's Advocate is there." (on 18cd4bb, both paths)."""
    session, wire, _manager, _voices = await at_the_table(finance)
    try:
        assert session.place == "boardroom"
        mark = len(texts(wire))
        await spoken(session, "Close the meeting.")
        await wait_for(lambda: any(boardroom.CLOSE_ASK in t for t in texts(wire)[mark:]), 30)
        await settled(wire, session)
        mark, start = len(texts(wire)), len(wire.messages)
        if path == "voice":
            await spoken(session, "I want to speak to Devil's Advocate.")
            # B3 0.3: in the boardroom no hand-over line; the agent itself speaks
            await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 30)
            await settled(wire, session)
        else:
            await session.control({"type": "text", "text": "I want to speak to Devil's Advocate."})
            # B3 0.3: in the boardroom no hand-over line; the agent itself speaks
            await wait_for(lambda: any(w == "devils_advocate" for w, _ in says(wire)[mark:]), 30)
            await settled(wire, session)
        replies = [str(o.get("reply") or "") for o in outcomes(wire, start)]
        assert not any(HAND_OVER in r for r in replies), replies  # B3 0.3
        assert not any("boardroom" in r.lower() for r in replies), replies
        assert not any(o.get("go_to") == "boardroom" for o in outcomes(wire, start))
        assert not any("boardroom" in t.lower() for t in texts(wire)[mark:]), texts(wire)[mark:]
    finally:
        await session.close()


async def test_f174_no_line_of_any_speaker_says_go_to_the_boardroom(finance: Any) -> None:
    session, wire, _manager = await _seated_not_started(finance)
    try:
        mark = len(says(wire))
        await session._say("conversation", "Good point. Let's head to the boardroom.", None, None, speaker=HOST)
        await session._say("conversation", "Let's go to the boardroom.", None, None, speaker="devils_advocate")
        await session._say("conversation", "The rent is the risk.", None, None, speaker="devils_advocate")
        await wait_for(lambda: any("rent is the risk" in t for t in texts(wire)[mark:]), 60)
        ours = [t for w, t in says(wire)[mark:] if w == "devils_advocate" or t.startswith("Good point")]
        assert "Good point." in ours and "The rent is the risk." in ours, ours  # (the agreement's own line may follow)
        assert not any("boardroom" in t.lower() for t in ours), ours
    finally:
        await session.close()


# --- F175: keep deliberating, with an agent's task ------------------------------------------------------------------
KEEP_WITH_TASK = "I want to deliberate bit more. I want regulatory and tax to counter Devil's Advocate's inputs."


@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f175_keep_deliberating_and_the_named_agent_answers_the_task(finance: Any, path: str) -> None:
    """10 Dec ~11:00: at the time-box question the owner said this and got no reply ("deliberate bit more" was not a
    keep-going answer; the turn went to Devil's Advocate, whose repeat was not said)."""
    session, wire, manager, state = await time_asked(finance)
    try:
        mark = len(says(wire))
        if path == "voice":
            await spoken(session, KEEP_WITH_TASK)
            await wait_for(lambda: any(w == "regulatory_tax" for w, _ in says(wire)[mark:]), 30)
        else:
            outcome = await manager.turn(session.session_id, KEEP_WITH_TASK)
            assert outcome.talking_to == "regulatory_tax" and outcome.started_run, outcome
            run = manager.orchestrator.runs[outcome.run_id]
            assert run.solo == "regulatory_tax"
            assert "Devil's Advocate" in run.message and "rent" in run.message.lower(), run.message  # its points
        assert state.floor.keep_going and state.asked is None
        assert not any(w == "devils_advocate" for w, _ in says(wire)[mark:])
    finally:
        await session.close()


def test_f175_keep_deliberating_phrasings() -> None:
    from app.conversation.floor import Floor

    for said in ("I want to deliberate bit more.", "Let's keep deliberating.", "Let's discuss a bit more.", "Not yet."):
        assert Floor().time_answer(said) == "keep", said
    assert Floor().time_answer("Let's move to the options.") == "options"


# --- F176: a spoken request for the local model switches the meeting to local -------------------------------------
LOCAL_ASK = "Continue. You can change over to the local model."


@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f176_continue_on_the_local_model(finance: Any, path: str) -> None:
    """10 Dec ~11:00: at "We've used about ₹62 so far. Shall I continue?" the owner said this; she said "Okay,
    carrying on." and stayed on Groq."""
    from app.api.settings import with_local_agents
    from app.conversation.manager import COST_GO, LIMIT_SWITCH, Asked

    session, wire, manager, _voices = await at_the_table(finance)
    try:
        sid = session.session_id
        state = manager.session(sid)
        router = manager.orchestrator.router
        router.cloud_allowed = True
        router.cloud = FakeProvider(name="groq", is_cloud=True)
        assert router.chain("cloud") != [router.local]
        state.asked = Asked(kind="cost", ref=state.floor.meeting)
        manager.cost.asked = True
        mark, events = len(texts(wire)), len(manager.bus.history())
        if path == "voice":
            await spoken(session, LOCAL_ASK)
            await wait_for(lambda: any(LIMIT_SWITCH in t for t in texts(wire)[mark:]), 30)
            reply = next(t for t in texts(wire)[mark:] if LIMIT_SWITCH in t)
        else:
            reply = (await manager.turn(sid, LOCAL_ASK)).reply
        assert reply == f"{COST_GO} {LIMIT_SWITCH}", reply
        assert router.stay_local and router.chain("cloud") == [router.local]  # the agents
        assert not manager._cloud_for_understanding()  # the Advisor's own calls
        badges = [e.data.get("text") for e in manager.bus.history()[events:] if e.data.get("kind") == "switching"]
        assert badges and badges[-1].startswith("Switching to Local"), badges
        header = with_local_agents({"preset": "groq", "label": "Groq", "model": "gpt-oss", "text": "Groq · gpt-oss"},
                                   router)  # fmt: skip
        assert header is not None and header["text"].startswith("Local") and "Groq" not in header["text"]
        again = await manager.turn(sid, "Switch to the local model.")  # the line once per meeting
        assert LIMIT_SWITCH not in again.reply and again.reply, again.reply
    finally:
        await session.close()


# --- F177: each Advisor line is sent to speech once -----------------------------------------------------------------
async def test_f177_the_close_summary_and_the_memo_line_are_spoken_once(finance: Any) -> None:
    """10 Dec: the founder heard the closing summary / memo line twice; the screen showed it once. Not reproduced with
    fake providers: each chunk of every line goes to speech once (a guard; see HANDOVER)."""
    session, wire, _manager, _voices = await at_the_table(finance)
    try:
        spoken_from, said_from = len(session.tts.spoken), len(says(wire))
        await spoken(session, "Close the meeting.")
        await wait_for(lambda: any(boardroom.CLOSE_ASK in t for t in texts(wire)[said_from:]), 30)
        await settled(wire, session)
        await spoken(session, "Yeah. Prepare the memo.")
        await wait_for(lambda: any("Thank you, everyone" in t for t in texts(wire)[said_from:]), 60)
        await settled(wire, session, 1.0)
        lines = texts(wire)[said_from:]
        assert len(lines) == len(set(lines)), lines  # on screen once
        chunks = Counter(session.tts.spoken[spoken_from:])
        assert not [c for c, n in chunks.items() if n > 1], chunks  # to speech once
        assert any("Shall I write the memo" in t for t in lines) and any("Writing the memo" in t for t in lines)
    finally:
        await session.close()


# --- F178: a one-to-one from Home stays with that agent -------------------------------------------------------------
HOME_TURNS = [
    "So we are discussing about opening an office in Dubai. What are your inputs on that?",
    "Now I want Devil's Advocate to give me an input on that.",
    "What's your take on the licensing costs?",
    "I don't see Devil's Advocate giving input. I only see you talking to me.",
    "Which risk worries you the most?",
]


async def test_f178_voice_five_turns_to_devils_advocate_from_home(finance: Any) -> None:
    """10 Dec ~11:15 by voice: on Home "I want to speak to Devil's Advocate.", then every owner turn got "Sure, I'll
    hand over to Devil's Advocate. Let's go to the boardroom; Devil's Advocate is there." again, Devil's Advocate
    introduced itself again, and the licensing question was answered by the Advisor."""
    session, wire, manager, _voices = golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await spoken(session, "I want to speak to Devil's Advocate.")
        await settled(wire, session)
        assert sum(t.startswith(HAND_OVER) for t in texts(wire)) == 1
        manager.router = eager_router("devils_advocate", chat_on=("licensing",))
        for said in HOME_TURNS:
            mark = len(says(wire))
            await spoken(session, said)
            await wait_for(lambda m=mark: any(w == "devils_advocate" for w, _ in says(wire)[m:]), 30)
            await settled(wire, session)
            after = says(wire)[mark:]
            assert not any(t.startswith(HAND_OVER) or INTRO in t for _, t in after), (said, after)
            assert not any(w == HOST for w, _ in after), (said, after)  # never the Advisor in its place
        assert sum(t.startswith(HAND_OVER) for t in texts(wire)) == 1
        assert manager.session(session.session_id).floor.talking_to == "devils_advocate"
    finally:
        await session.close()


async def test_f178_typed_turns_stay_with_the_agent_until_the_owner_names_someone_else(finance: Any) -> None:
    session, _wire, manager, _voices = golden(finance)
    await session.start()
    try:
        sid = session.session_id
        await manager.turn(sid, "I want to speak to Devil's Advocate.")
        manager.router = eager_router("devils_advocate", chat_on=("licensing",))
        for said in HOME_TURNS:
            outcome = await manager.turn(sid, said)
            assert outcome.talking_to == "devils_advocate" and HAND_OVER not in outcome.reply, (said, outcome)
            assert outcome.started_run and manager.orchestrator.runs[outcome.run_id].solo == "devils_advocate"
        manager.router = None
        other = await manager.turn(sid, "I want to speak to the Financial Analyst.")
        assert other.reply.startswith(HAND_OVER) and other.talking_to == "financial_analyst"  # someone else named
    finally:
        await session.close()


# --- F179: a one-to-one after the meeting carries its decision ------------------------------------------------------
@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_f179_a_one_to_one_after_the_closed_meeting_keeps_its_topic_and_findings(finance: Any, path: str) -> None:
    """10 Dec ~11:15: right after the Dubai meeting, a one-to-one with Devil's Advocate showed "Your next decision"
    and gave generic risks: no Dubai, no licences, no Financial Analyst figures."""
    session, wire, manager, _voices = await at_the_table(finance)
    try:
        sid = session.session_id
        await manager.turn(sid, "Close the meeting.")
        await manager.turn(sid, "Keep it open.")
        await manager.turn(sid, "Thanks.")  # a turn after the close: the meeting's record is put away
        assert manager.session(sid).record is None
        if path == "voice":
            await spoken(session, "I want to speak to Devil's Advocate.")
            await settled(wire, session)
            start = len(wire.messages)
            await spoken(session, "What are the biggest risks?")
            await wait_for(lambda: any(o.get("started_run") for o in outcomes(wire, start)), 30)
            outcome = next(o for o in outcomes(wire, start) if o.get("started_run"))
            run_id, topic = outcome["run_id"], outcome.get("topic")
        else:
            await manager.turn(sid, "I want to speak to Devil's Advocate.")
            asked = await manager.turn(sid, "What are the biggest risks?")
            run_id, topic = asked.run_id, asked.topic
        assert topic == "Should we open an office in Dubai?", topic
        context = manager.orchestrator.runs[run_id].context.meeting
        assert "Dubai" in context and "Financial Analyst" in context, context
        assert "30,000" in context or "runway" in context.lower(), context  # the analyst's figures
    finally:
        await session.close()


def test_f178_the_same_answer_to_a_new_question_is_still_an_answer() -> None:
    """In the simulator (fake agents answer the same words each time) the second question to Devil's Advocate got
    silence: the guard drops a line said twice in a row. A new owner turn is answered "I covered that earlier: …"."""
    from app.conversation.floor import COVERED, NOTHING_MORE, Floor

    floor = Floor()
    line = "No challenge from me yet; I'd want the costs confirmed first."
    assert floor.guard("devils_advocate", line, answer=True) == line
    again = floor.asked_again(line)
    assert again == COVERED.format(recap=line)
    assert floor.guard("devils_advocate", again, answer=True) == again
    assert floor.guard("devils_advocate", line, answer=True) == NOTHING_MORE  # asked a third time: still an answer
    assert floor.asked_again("Market Scout?") == "Market Scout?"  # a short call is never "asked again"
