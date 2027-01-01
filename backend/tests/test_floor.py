"""MEETING_SPEC §3 and §5: the role cards (data) and the floor state machine, as units."""

from __future__ import annotations

from pathlib import Path

from app.agents import role_cards
from app.conversation.floor import (
    COVERED,
    HOST,
    TIME_BOX_S,
    Command,
    Floor,
    FloorState,
    finish_answer,
    finish_or_stop,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# --- §5 floor control -------------------------------------------------------------------------------------------------
def test_talk_to_switch_and_back() -> None:
    floor = Floor()
    assert floor.state is FloorState.ADVISOR and floor.holder() == "advisor"
    floor.talk_to("market_scout")
    assert floor.state is FloorState.AGENT and floor.talking_to == "market_scout" and floor.holder() == "market_scout"
    floor.talk_to("financial_analyst")  # a new "speak to Y" switches to Y at once (F61)
    assert floor.talking_to == "financial_analyst"
    floor.back()
    assert floor.state is FloorState.ADVISOR and floor.talking_to is None


def test_a_talk_request_pauses_a_pending_proposal_and_a_new_decision_replaces_it() -> None:
    floor = Floor()
    floor.propose("Should we open an office in Dubai?", "r1")
    floor.talk_to("market_scout")
    assert floor.pending is not None and floor.pending.paused
    floor.propose("Should we hire a sales lead?", "r2")
    assert floor.pending.question == "Should we hire a sales lead?" and not floor.pending.paused
    floor.agreed()
    assert floor.pending is None and floor.approved  # the meeting's one approval (§9)


def test_round_closing_closed() -> None:
    floor = Floor()
    floor.open_round("r1", "Should we open an office in Dubai?", "thorough")
    assert floor.state is FloorState.ROUND and floor.in_meeting and floor.depth == "thorough"
    floor.talk_to("market_scout")
    floor.back()
    assert floor.state is FloorState.ROUND  # back to the agenda, not to Home
    floor.closing()
    assert floor.state is FloorState.CLOSING and floor.in_meeting
    floor.closed()
    assert floor.state is FloorState.CLOSED and not floor.in_meeting and floor.meeting is None
    assert not floor.may_speak("market_scout") and floor.may_speak("advisor")  # agents have left the table


def test_command_priority() -> None:
    assert Floor.first([Command.KEEP, Command.CLOSE, Command.JOIN]) is Command.CLOSE
    assert Floor.first([Command.MEMO, Command.STOP]) is Command.STOP
    assert Floor.first([]) is None


def test_drift_counts_off_charter_one_to_one_turns_only_in_a_meeting() -> None:
    floor = Floor()
    assert not floor.count_one_to_one(on_topic=False)  # no meeting: no drift rule
    floor.open_round("r1", "Dubai office")
    assert not any(floor.count_one_to_one(on_topic=True) for _ in range(6))  # on the objective: never
    steps = [floor.count_one_to_one(on_topic=False) for _ in range(8)]
    assert steps == [False, False, False, True, False, False, False, True]  # every fourth off-charter turn


def test_the_time_box_offer_comes_once_and_never_after_keep_going() -> None:
    clock = Clock()
    floor = Floor(clock=clock)
    floor.open_round("r1", "Dubai office", "quick")
    clock.now = 0.5 * TIME_BOX_S["quick"]
    assert not floor.time_offer_due()
    clock.now = 0.85 * TIME_BOX_S["quick"]
    assert floor.time_offer_due()
    assert not floor.time_offer_due()  # once
    assert floor.time_answer("Let's keep going") == "keep" and floor.keep_going
    floor.open_round("r2", "Pune hire", "thorough")  # a new meeting: the guide starts again
    clock.now += 0.9 * TIME_BOX_S["thorough"]
    assert floor.time_offer_due()
    assert floor.time_answer("Move to the options") == "options"
    assert floor.time_answer("What is our runway?") is None


def test_nothing_ever_loops() -> None:
    floor = Floor()
    line = "Demand for our product in Dubai is still unproven. Enquiries are growing."
    assert floor.guard("market_scout", line, answer=True) == line
    assert floor.guard("market_scout", line, answer=True) is None  # never twice in a row
    assert floor.guard("advisor", "Market Scout?") == "Market Scout?"
    covered = floor.guard("market_scout", line, answer=True)
    assert covered == COVERED.format(recap="Demand for our product in Dubai is still unproven.")
    assert floor.guard("advisor", "Market Scout?") == "Market Scout?"  # a short call is never "covered"
    floor.closed()
    assert floor.guard("market_scout", "Anything else.") is None  # CLOSED: agents are silent


def test_finish_or_stop() -> None:
    assert finish_or_stop("the Market Scout") == "Shall I let the Market Scout finish the point, or stop now?"
    assert finish_answer("Let them finish") == "finish"
    assert finish_answer("finish") == "finish"
    assert finish_answer("Stop now") == "stop"
    assert finish_answer("now") == "stop"
    assert finish_answer("What is our runway?") is None


# --- §3 role cards ----------------------------------------------------------------------------------------------------
def test_every_seat_has_a_card_with_the_spec_fields() -> None:
    every = role_cards.cards()
    for agent in ("advisor", "financial_analyst", "market_scout", "librarian", "regulatory_tax", "people_ops"):
        card = every[agent]
        assert card.purpose and card.may_speak_about and card.must_not_speak_about and card.sources
        assert card.reports and card.dont_know
    assert "once per round" in every["devils_advocate"].purpose


def test_the_card_is_in_the_agents_prompt_block() -> None:
    block = role_cards.prompt_block("market_scout")
    assert "## Your role card" in block and "You must not speak about" in block
    assert "I don't know; I'd need" in block


def test_whose_question_it_is_and_the_seat_order() -> None:
    team = ["financial_analyst", "market_scout", "regulatory_tax", "people_ops", "librarian"]
    assert role_cards.owner_of("What does the Dubai office cost us in tax?", team) == "regulatory_tax"
    assert role_cards.owner_of("What is our runway?", team) == "financial_analyst"
    assert role_cards.owner_of("Who are our rivals there?", team) == "market_scout"
    assert role_cards.owner_of("What's the weather like?", team) is None
    assert role_cards.seat_order(["market_scout", "people_ops", "financial_analyst", "librarian"]) == [
        "librarian",
        "financial_analyst",
        "market_scout",
        "people_ops",
    ]


def test_a_damaged_card_file_never_stops_a_run(tmp_path: Path) -> None:
    bad = tmp_path / "role_cards.json"
    bad.write_text("{not json", encoding="utf-8")
    assert role_cards.cards(bad) == {}
    assert role_cards.card("market_scout", bad).purpose == ""
    assert role_cards.owner_of("tax", ["regulatory_tax"], bad) is None


def test_a_new_meeting_reports_afresh_and_now_in_a_question_is_not_stop() -> None:
    floor = Floor()
    line = "Demand for our product in Dubai is still unproven. Enquiries are growing."
    floor.open_round("r1", "Dubai office")
    assert floor.guard("market_scout", line, answer=True) == line
    floor.closed()
    floor.open_round("r2", "Dubai office")  # the same question again: never "I covered that earlier"
    assert floor.guard("market_scout", line, answer=True) == line
    assert finish_answer("What do we know now about rents?") is None
    assert finish_answer("Okay, stop now please.") == "stop"


# --- MEETING_SPEC §11 -----------------------------------------------------------------------------------------
def _meeting() -> Floor:
    now = [0.0]
    floor = Floor(clock=lambda: now[0])
    floor.open_round("run_1", "Should we open an office in Dubai?")
    floor.now = now  # type: ignore[attr-defined]
    return floor


def test_hands_queue_in_order_once_each_and_the_owner_tap_wins() -> None:
    floor = _meeting()
    floor.raise_hand("devils_advocate")
    floor.raise_hand("market_scout")
    floor.raise_hand("devils_advocate")
    assert floor.hands == ["devils_advocate", "market_scout"]
    floor.tap("librarian")  # the owner's choice wins; the hands wait
    assert floor.talking_to == "librarian" and floor.hands == ["devils_advocate", "market_scout"]
    floor.back()
    floor.give_hand("devils_advocate")
    assert floor.hands == ["market_scout"]


def test_no_hands_outside_a_meeting() -> None:
    floor = Floor()
    floor.raise_hand("devils_advocate")
    assert floor.hands == []


def test_the_agenda_waits_for_the_owner_once() -> None:
    floor = _meeting()
    floor.wait_for_owner("run_1", "concur")
    assert floor.snapshot()["waiting"] == "concur"
    assert floor.owner_answered() == ("run_1", "concur")
    assert floor.owner_answered() is None


def test_moderation_once_per_agent_after_the_time() -> None:
    floor = _meeting()
    floor.one_to_one_s = 120
    floor.talk_to("librarian")
    assert not floor.moderation_due(["financial_analyst"])  # too soon
    floor.now[0] = 130  # type: ignore[attr-defined]
    assert not floor.moderation_due([])  # nobody else is waiting
    assert floor.moderation_due(["financial_analyst"])
    assert not floor.moderation_due(["financial_analyst"])  # "carry on": never again for this agent


def test_total_silence_after_thanks_until_the_owner_starts_again() -> None:
    floor = _meeting()
    floor.closed()
    floor.thanks_coming()
    assert floor.guard(HOST, "Okay, I'll keep it open. I'll put a review in 30 days. Thank you, everyone.")
    assert floor.guard(HOST, "The memo is ready.") is None
    assert floor.guard(HOST, "Anything else you'd like to discuss on this?") is None
    floor.wake()
    assert floor.guard(HOST, "Our runway is about eleven months.")
