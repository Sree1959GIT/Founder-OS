"""B1e of Context & deliberation: the founder's voice test on 65ddfa6 (12 Dec, local qwen3:8b and cloud Groq; the same
failures on both). Fake providers only. Each item is tested through the voice path (the fake recogniser hears the
words) and, where it applies, the typed path; each test fails on 65ddfa6 (guards are marked as such). The browser
checks for items 1-3 are in `frontend/e2e/b1e.spec.ts`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.voice import boardroom
from app.voice.cast import HOST
from tests.test_b1d import heard_all, turn
from tests.test_fix_round11 import at_the_table, settled, spoken
from tests.test_m7g2b import finance as finance_fixture
from tests.test_meeting_golden import says
from tests.test_meeting_golden_f107 import asked_of
from tests.test_voice_round2 import wait_for

finance = finance_fixture
DA = "devils_advocate"
FA = "financial_analyst"


async def say(session: Any, wire: Any, text: str) -> list[tuple[str, str]]:
    mark = len(says(wire))
    heard_all(session)
    await spoken(session, text)
    await asyncio.sleep(0.3)
    await settled(wire, session)
    return says(wire)[mark:]


async def gated(finance: Any) -> tuple[Any, Any, Any, Any]:
    """The meeting heard, Devil's Advocate given the floor, then the spend check-in ("We've used about … Shall I
    continue?") with a call waiting at the gate, as on Groq on 12 Dec (the fake model's calls wait there too)."""
    session, wire, manager, _ = await at_the_table(finance)
    await say(session, wire, "Devil's Advocate, what worries you most?")
    state = manager.session(session.session_id)
    assert state.floor.talking_to == DA
    await session.control({"type": "dev_cost_check"})
    await settled(wire, session)
    assert any("Shall I continue?" in t for _s, t in says(wire)[-3:])
    return session, wire, manager, state


# --- item 2: the approval resumes --------------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Continue, please.", "Continue.", "Yes, carry on."])
async def test_item2_continue_resumes_the_waiting_agent(finance: Any, answer: str) -> None:
    session, wire, manager, state = await gated(finance)
    # the founder asks while the check-in waits: never silence, her question again (no call that waits for good)
    lines = await say(session, wire, "Devil's Advocate, are you okay with our priorities?")
    assert lines and any("Shall I continue?" in t for s, t in lines if s == HOST), lines
    assert manager.cost_waiting(state)
    lines = await say(session, wire, answer)
    assert (HOST, "Okay, carrying on.") in lines, lines
    assert not manager.cost_waiting(state)
    # the meeting goes on: Devil's Advocate answers the next question at once
    lines = await say(session, wire, "Is the answer ready?")
    assert any(s == DA for s, _t in lines), lines


@pytest.mark.asyncio
async def test_item2_typed_continue_and_the_button(finance: Any) -> None:
    session, _wire, manager, state = await gated(finance)
    outcome = await asyncio.wait_for(manager.turn(session.session_id, "Continue, please."), 20)
    assert outcome.reply == "Okay, carrying on."
    assert not manager.cost_waiting(state)


@pytest.mark.asyncio
async def test_item2_the_rest_endpoint_continues_even_after_another_rule_wiped_her_question(finance: Any) -> None:
    session, _wire, manager, state = await gated(finance)
    state.asked = None  # another rule took the turn (an add, a respond …) and her question went with it
    outcome = manager.continue_spend(session.session_id)
    assert outcome is not None and outcome.reply == "Okay, carrying on."
    assert not manager.cost_waiting(state)


# --- item 1: a named agent answers at the table, never a hand-over and never silence ----------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_item1_a_named_agent_answers_at_the_table_in_an_open_meeting(finance: Any, path: str) -> None:
    """12 Dec: "Financial Analyst, do you think we can spend that kind of money?" gave "Sure, I'll hand over to the
    Financial Analyst." and then nothing. Now no hand-over line: he answers at the table, the meeting stays open."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        state = manager.session(session.session_id)
        seats = list(state.floor.seats() or [])
        words = "Financial Analyst, do you think we can spend that kind of money?"
        lines, outcome = await turn(path, session, wire, manager, words)
        await wait_for(lambda: any(s == FA for s, _t in says(wire)), 20)
        assert boardroom.hand_over_to(FA) not in [t for _s, t in lines], lines
        await wait_for(lambda: asked_of(manager, FA), 10)
        assert "spend that kind of money" in asked_of(manager, FA)[-1]
        assert state.floor.in_meeting and state.floor.talking_to == FA and state.floor.seats() == seats
        assert outcome is None or outcome.reply == ""
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1_the_prioritiser_just_seated_answers_the_next_question(finance: Any) -> None:
    """Guard: "Can I get Prioritiser?" then "What should be our priority now?": she answers (never nothing)."""
    session, wire, _manager, _ = await at_the_table(finance)
    try:
        await say(session, wire, "Can I get Prioritiser?")
        mark = len(says(wire))
        await say(session, wire, "What should be our priority now?")
        await wait_for(lambda: any(s == "prioritiser" for s, _t in says(wire)[mark:]), 20)
        assert not [t for s, t in says(wire)[mark:] if t.startswith("Prioritiser here")]
    finally:
        await session.close()


# --- item 3: Mute only turns off the founder's mic ------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["mute", "mode"])
async def test_item3_mute_mid_utterance_never_leaves_the_voice_paused(finance: Any, how: str) -> None:
    """12 Dec: muting during the findings silenced the team; unmuting brought her back. A sound had paused her (the
    start of an utterance while she spoke); Mute stops the frames, so nothing ever ended that utterance and the pause
    stayed. Now Mute (and a change of mode) drops the half-heard utterance and she plays on."""
    import numpy as np

    from app.voice.audio import IN_RATE, float_to_pcm16
    from tests.test_voice import make, stream
    from tests.test_voice_round2 import AnyVoice

    session, wire, *_ = make(finance, ["What is our churn?"], mode="duplex")
    session.vad = AnyVoice()
    await session.start()
    try:
        session.speaking_until = session.clock() + 30  # the findings are being said
        tone = (0.2 * np.sin(np.arange(int(0.3 * IN_RATE)) / 5)).astype(np.float32)  # 300 ms: under a barge-in
        await stream(session, float_to_pcm16(tone))
        assert wire.of("pause") and session.paused_at is not None
        if how == "mute":
            await session.control({"type": "mute", "muted": True})
        else:
            await session.control({"type": "mode", "mode": "ptt"})
        assert session.paused_at is None and wire.of("resume")  # she plays on
        assert not wire.of("interrupt")  # nothing she was saying is cut
        if how == "mute":
            await stream(session, float_to_pcm16(tone))  # a muted mic is heard by nothing
            await asyncio.sleep(0.2)
            assert len(wire.of("pause")) == 1 and not wire.of("transcript")
            await session.control({"type": "mute", "muted": False})
            assert not session.muted
    finally:
        await session.close()


# --- item 4: the holding line is rare ---------------------------------------------------------------------------------
def test_item4_the_holding_line_waits_about_one_and_a_half_seconds() -> None:
    """12 Dec: "One moment." on almost every turn, so ~6 s. Changed on purpose by the founder's F27 (31 Dec: "I wondered
    if she had gone"): ~1.5 s, under a new name, so that `TURN_HOLD_S=6` in an existing .env no longer holds it back."""
    from app.config import Settings

    assert Settings(_env_file=None).holding_line_s == 1.5  # type: ignore[call-arg]


@pytest.mark.asyncio
async def test_item4_at_most_one_holding_line_per_turn(finance: Any) -> None:
    """A slow agent: the turn's watchdog, the agent's watchdog and the acknowledgement each wanted a line ("One
    moment.", "Let me look at that…"). Now one holding line for the turn, whichever comes first. Updated to B2 A2
    (founder rule, 13 Dec): for a question addressed to an agent that one is none at all (its seat shows it)."""
    from app.conversation.manager import is_hold
    from tests.test_b1c import SlowModel, with_model
    from tests.test_b1d import _agent_hangs, chat

    session, wire, manager, _ = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(0.0, chat("Okay.")), hold=0.3, limit=3.0)
        _agent_hangs(manager)
        mark = len(says(wire))
        await turn("voice", session, wire, manager, "Financial Analyst, can we spend that kind of money?")
        await asyncio.sleep(1.5)
        holding = [t for _s, t in says(wire)[mark:] if is_hold(t) or t == boardroom.LOOK_AT_THAT]
        # B4-fix3 F27 (founder, 31 Dec: "every wait gets exactly one"): one, in the agent's own voice, never hers
        assert len(holding) == 1, says(wire)[mark:]
        assert [s for s, t in says(wire)[mark:] if is_hold(t)] == ["financial_analyst"], says(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item4_never_a_holding_line_while_a_line_plays(finance: Any) -> None:
    """Never while an agent speaks or is about to: the watchdog fires while a line is still playing: no line."""
    from app.conversation.manager import is_hold
    from tests.test_b1c import SlowModel, understood, with_model

    session, wire, manager, _ = await at_the_table(finance)
    try:
        with_model(manager, SlowModel(1.2, understood("chat", "Dubai rents are high.")), hold=0.3, limit=5.0)
        mark = len(says(wire))
        heard_all(session)
        session.speaking_until = session.clock() + 30  # an agent's line is still being heard
        task = asyncio.ensure_future(session.control({"type": "text", "text": "What do you think about the rent?"}))
        await asyncio.sleep(1.0)
        assert not [t for _s, t in says(wire)[mark:] if is_hold(t)], says(wire)[mark:]
        await task
    finally:
        await session.close()


# --- item 5: back to the cloud model, by voice and from Settings, with no restart ------------------------------------
def test_item5_cloud_requests_in_the_words_the_recogniser_hears() -> None:
    from app.conversation.turn_step import cloud_request, local_request

    for said in ["Switch to the cloud model.", "Switch to Groq.", "Switch to Grok.", "Switch to Grokki.",
                 "Switch to growth.", "Switch to the growth model.", "Can we switch to draw?", "Use the Grok key.",
                 "Go back to the cloud.", "Switch from local to the cloud model."]:  # fmt: skip
        assert cloud_request(said), said
    for said in ["What drives growth?", "We need growth in Dubai.", "Don't switch to the cloud.", "Draw the chart.",
                 "Are you on the cloud model?", "Should we move our data to the cloud?",
                 "Switch to local."]:  # fmt: skip
        assert not cloud_request(said), said
    assert local_request("Switch from the cloud to local.") and not cloud_request("Switch from the cloud to local.")


def _cloud_on(manager: Any) -> None:
    from app.llm.fake import FakeProvider

    router = manager.orchestrator.router
    router.cloud_allowed = True
    router.cloud = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["voice", "typed"])
@pytest.mark.parametrize("words", ["Switch to the cloud model.", "Switch to Grokki."])
async def test_item5_switch_to_local_then_back_to_the_cloud_by_voice(finance: Any, path: str, words: str) -> None:
    """12 Dec: "switch to local" stuck; there was no way back to the cloud without a server restart."""
    from app.conversation.manager import ON_CLOUD
    from tests.test_b1_turn_step import home
    from tests.test_b1b import turn_text

    session, wire, manager = await home(finance)
    try:
        _cloud_on(manager)
        router = manager.orchestrator.router
        await turn_text(path, session, wire, manager, "Switch to local.")
        assert router.stay_local is True and manager.model_mode == "local"
        brief, reply = await turn_text(path, session, wire, manager, words)
        assert brief["rule"] == "cloud" and brief["advisor_calls"] == 0, brief
        assert reply == ON_CLOUD, reply
        assert router.stay_local is False and manager.owner_local is False and manager.model_mode == "cloud"
        assert router.chain("cloud", agent_type="advisor")[0].is_cloud  # the next call goes to the cloud model
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item5_with_no_cloud_model_she_says_where_a_key_is_added(finance: Any) -> None:
    from app.conversation.manager import NO_CLOUD
    from tests.test_b1_turn_step import home
    from tests.test_b1b import turn_text

    session, wire, manager = await home(finance)
    try:
        _brief, reply = await turn_text("typed", session, wire, manager, "Switch to the cloud model.")
        assert reply == NO_CLOUD and manager.model_mode == "local"
    finally:
        await session.close()


def test_item5_settings_local_only_or_cloud_only_applies_at_once(settings: Any) -> None:
    from fastapi.testclient import TestClient

    from app.llm.fake import FakeProvider
    from app.main import create_app

    app = create_app(settings.model_copy(update={"auto_load_sample_data": False}))
    with TestClient(app) as client:
        assert client.put("/api/settings/model-mode", json={"mode": "cloud"}).status_code == 409  # no cloud model
        router = app.state.conversation.orchestrator.router
        router.cloud_allowed = True
        router.cloud = FakeProvider(name="groq", model="openai/gpt-oss-120b", is_cloud=True)
        body = client.put("/api/settings/model-mode", json={"mode": "local"}).json()
        assert body["model_mode"] == "local" and router.stay_local is True  # live, no restart
        assert client.get("/api/settings").json()["model_mode"] == "local"
        body = client.put("/api/settings/model-mode", json={"mode": "cloud"}).json()
        assert body["model_mode"] == "cloud" and body["cloud_possible"] is True and router.stay_local is False
        assert app.state.conversation.model_mode == "cloud"


# --- item 6: no claim of an action the app did not do -----------------------------------------------------------------
def test_item6_the_gate_strips_claims_and_says_where_it_is_done() -> None:
    from app.conversation import gate

    said = gate.line("I'll use the Grok key… Let me do that right away.")
    assert said == gate.CANT_SETUP and "Settings" in said
    assert gate.line("I've added your Groq key in the settings.") == gate.CANT_SETUP
    assert gate.line("I've switched to the cloud model for you.") == ""  # F146: switch talk goes quietly
    assert gate.line("I'll email the landlord today.") == gate.CANT_EXTERNAL
    assert gate.line("Rent is high. Let me do that right away.") == "Rent is high."
    for kept in ["I'll look at the numbers. Rent is the biggest cost.", "Let me check the runway first.",
                 "I'll update the financial model with these numbers.",
                 "Sure, I'll hand over to the Financial Analyst.", "We're on the cloud model now."]:  # fmt: skip
        assert gate.line(kept) == kept, kept


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["voice", "typed"])
async def test_item6_a_model_reply_that_claims_an_action_is_never_said(finance: Any, path: str) -> None:
    from app.conversation import gate
    from tests.test_b1_turn_step import home
    from tests.test_b1c import SlowModel, understood, with_model

    session, wire, manager = await home(finance)
    try:
        claim = "Sure, I'll update your Groq key settings now. Let me do that right away."
        with_model(manager, SlowModel(0.0, understood("chat", claim)), hold=5.0, limit=10.0)
        lines, _outcome = await turn(path, session, wire, manager, "Can you fix that for me?")
        said = " ".join(t for _s, t in lines)
        assert "Let me do that" not in said and "I'll update" not in said, lines
        assert gate.CANT_SETUP in said, lines
    finally:
        await session.close()


# --- items 7 and 8: the Advisor chairs; agents never re-introduce themselves with a question pending -----------------
def _agent_slow(manager: Any, delay: float) -> None:
    orch = manager.orchestrator
    original = orch._execute

    async def execute(run: Any) -> Any:
        if getattr(run, "solo", None):
            await asyncio.sleep(delay)
        return await original(run)

    orch._execute = execute


def test_item8_an_answer_never_reintroduces_the_agent() -> None:
    from app.conversation import gate

    assert gate.no_self_intro("Mm, good. Financial Analyst here.", "Financial Analyst") == ""
    assert gate.no_self_intro("Financial Analyst here. We can afford it.", "Financial Analyst") == "We can afford it."
    assert gate.no_self_intro("This is the Financial Analyst. Rent is high.", "Financial Analyst") == "Rent is high."
    kept = "The Financial Analyst view: rent is high."
    assert gate.no_self_intro(kept, "Financial Analyst") == kept


@pytest.mark.asyncio
async def test_item8_asked_again_while_his_answer_is_coming_no_reintroduction(finance: Any) -> None:
    """12 Dec: "Financial Analyst here. Which numbers shall we look at?" with her question still open. Now: given the
    floor again while his answer is still being made, he says no opening; the answer follows."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent_slow(manager, 4.0)
        mark = len(says(wire))
        heard_all(session)
        await spoken(session, "Financial Analyst, do you think we can spend that kind of money?")
        await asyncio.sleep(0.5)
        await spoken(session, "I want Financial Analyst to respond.")
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 20)
        await settled(wire, session)
        fa = [t for s, t in says(wire)[mark:] if s == FA]
        assert not [t for t in fa if t.startswith("Financial Analyst here") or "shall we look at" in t], fa
        assert len([r for r in manager.orchestrator.runs.values() if getattr(r, "solo", None) == FA]) == 1
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item7_an_agent_never_starts_unasked_after_the_floor_went_back_to_her(finance: Any) -> None:
    """Founder rule: the Advisor chairs. The owner thanked the agent and turned back to her while its answer was still
    being made: the answer is not said over the chair (it is on screen)."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent_slow(manager, 1.5)
        await say(session, wire, "I want to speak to the Financial Analyst.")
        mark = len(says(wire))
        await spoken(session, "What would three support hires cost us?")
        # his answer is being made (CI: under load the turn came after the tap and went to her as a new decision)
        await wait_for(lambda: asked_of(manager, FA), 20)
        # the owner turned back to the Advisor (a tap on her face) before the answer was ready (B1f: an explicit move
        # by the owner, never a floor reset of the system's own)
        manager.talk_to(session.session_id, "advisor")
        await asyncio.sleep(3.0)
        await settled(wire, session)
        assert not [t for s, t in says(wire)[mark:] if s == FA and "hold" not in t.lower()], says(wire)[mark:]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item8_back_to_the_agent_after_another_was_asked_he_answers(finance: Any) -> None:
    """Simulator floor_6dec_pm: the Financial Analyst is asked, the Devil's Advocate is asked while his answer is still
    coming, then "I want Financial Analyst to answer my question": he answers (never silence and "Anything else…")."""
    session, wire, manager, _ = await at_the_table(finance)
    try:
        _agent_slow(manager, 1.5)
        await say(session, wire, "What would three support hires cost us?")
        heard_all(session)
        await spoken(session, "Can I get response from Financial Analyst?")
        await asyncio.sleep(0.3)
        await spoken(session, "Can I have Devil's Advocate comment on that?")
        await asyncio.sleep(0.3)
        mark = len(says(wire))
        await spoken(session, "I want Financial Analyst to answer my question")
        await wait_for(lambda: any(s == FA and len(t.split()) > 4 for s, t in says(wire)[mark:]), 20)
    finally:
        await session.close()


def test_item1_another_agents_nothing_new_is_still_his_answer() -> None:
    """Simulator floor_6dec_pm (B1e): the Devil's Advocate said "Nothing new from me beyond what I said earlier.", then
    "I want Financial Analyst to answer my question" got the same words from the Financial Analyst. With no hand-over
    line between them any more, the floor dropped them as a repeat: silence."""
    from app.conversation.floor import NOTHING_EITHER, NOTHING_MORE, Floor

    floor = Floor()
    q = "What would three support hires cost us?"
    assert floor.guard(DA, NOTHING_MORE, answer=True, question=q) == NOTHING_MORE
    assert floor.guard(FA, NOTHING_MORE, answer=True, question=q) == NOTHING_EITHER  # his own words, never silence
    assert floor.guard(FA, NOTHING_EITHER, answer=True, question=q) is None  # his own line twice in a row: never


@pytest.mark.asyncio
async def test_item1_asked_again_after_his_answer_was_cut_he_recaps_it(finance: Any) -> None:
    """Simulator floor_6dec_pm, with its fake model ("OK." to everything): the Financial Analyst's answer is cut off by
    "Can I have Devil's Advocate comment on that?"; "I want Financial Analyst to answer my question" then gets his
    answer (a recap of his finding), never silence and never the Devil's Advocate's words again."""
    import tests.test_meeting_golden as g
    from app.llm.fake import FakeProvider
    from tests.test_meeting_golden_f107 import HIRING

    real = g.FakeProvider
    g.FakeProvider = lambda default=None, **k: FakeProvider(**k)  # type: ignore[assignment]
    try:
        session, wire, _manager, _voices = g.golden(finance, "always")
    finally:
        g.FakeProvider = real
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await g.meeting(session, wire)
        for text, pause in [
            (HIRING, 3.5),
            ("I want to speak to the Market Scout", 1.5),
            ("What would three support hires cost us?", 2.5),
        ]:
            await g.say(session, text)
            await asyncio.sleep(pause)
        # B4-fix6 F48: his second answer is a whole recap now (it was a bare "From what I found."), cut as it begins
        before = len(says(wire))
        await g.say(session, "Can I get response from Financial Analyst?")
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[before:]), 15)
        await session._barge_in_now("voice")
        await g.say(session, "Can I have Devil's Advocate comment on that?")
        await asyncio.sleep(1.6)
        mark = len(says(wire))
        await g.say(session, "I want Financial Analyst to answer my question")
        await wait_for(lambda: any(s == FA for s, _t in says(wire)[mark:]), 15)
        fa = [t for s, t in says(wire)[mark:] if s == FA]
        recap = [t for t in fa if t.startswith("I covered that earlier: ")]
        assert recap and recap[0].startswith("I covered that earlier: A full Dubai office is modelled at "), fa
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item1_named_mid_agenda_the_agent_keeps_the_floor_for_a_follow_up(finance: Any) -> None:
    """Windows CI (B1e): named while the agenda was still being said, the agent answered at the table and the floor
    went straight back to the Advisor (the agenda resumed at once, as after her own hand-over), so "Thank you." or a
    follow-up no longer reached the agent. The owner's own choice holds the floor; the agenda waits for the quiet."""
    import tests.test_meeting_golden as g

    session, wire, manager, _voices = g.golden(finance)
    await session.start()
    try:
        await asyncio.sleep(0.05)
        await g.say(session, g.DUBAI)
        await g.said_after(wire, 0, lambda t: t.endswith(g.DEEPER), 15)
        await g.say(session, "Yes")
        await g.said_after(wire, 0, lambda t: t.endswith("Anyone else, or fewer?"), 15)
        await g.say(session, "That's fine")
        await g.said_after(wire, 0, lambda t: t.endswith("what do we know?"), 30)  # the agenda is being said
        mark = len(says(wire))
        await g.say(session, "Devil's Advocate, what worries you most?")
        await wait_for(lambda: any(s == DA for s, _t in says(wire)[mark:]), 20)
        state = manager.session(session.session_id)
        await asyncio.sleep(1.0)
        assert state.floor.talking_to == DA and not state.floor.handed
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item7_the_opening_line_begun_is_never_said_again_in_the_room(finance: Any) -> None:
    """Windows CI simulator (messy_6dec): the owner spoke while "Let me bring in the team on …" was being heard; after
    "We're in the boardroom now." the introductions resumed and that opening line was said again. Begun once, it is
    stale on the replay (the introductions themselves continue)."""
    import dataclasses

    from app.voice.session import BRING_IN, _Say

    session, _wire, _manager, _voices = await at_the_table(finance)
    try:
        lead = _Say("conversation", f"{BRING_IN} on opening an office in Dubai.", "run_x", None, 0, intro=True)
        intro = dataclasses.replace(lead, text="Financial Analyst here.", speaker=FA)
        assert not session._stale(lead)
        session._leads_begun.add((lead.run_id, lead.text))  # as the speaker records it when the line starts
        assert session._stale(lead) and not session._stale(intro)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_item7_an_older_voice_turn_never_takes_back_a_floor_given_since(finance: Any) -> None:
    """Windows CI (`test_b1b` thanks-typed): the voice turn "I agree" was still waiting to resume the agenda when a
    typed "I want to speak to Devil's Advocate." gave him the floor; ending, that older turn took the floor back to the
    Advisor ("a hand-over that gave no answer"), so "Thank you." no longer reached him. A floor given since is the
    owner's choice: the older turn leaves it, and the agenda waits for the quiet."""
    from app.voice.metrics import TurnMetric
    from app.voice.session import _Say

    session, _wire, manager, _voices = await at_the_table(finance)
    try:
        turn = TurnMetric(session_id=session.session_id, text="I agree")
        turn.first_audio_ms = 1.0  # her reply to it was heard
        session.current_turn = turn
        session._owner_asked = None  # "Would you like to decide…" answered by that turn
        session._agenda_held = [_Say("answer", "Market Scout?", None, None, 0, kind="call")]
        waiting = asyncio.ensure_future(session._resume_after(turn))
        await asyncio.sleep(0.05)
        await manager.turn(session.session_id, "I want to speak to Devil's Advocate.")  # typed, meanwhile
        await asyncio.wait_for(waiting, 90)
        assert manager.session(session.session_id).floor.talking_to == DA
    finally:
        await session.close()
