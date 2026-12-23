"""`scripts/meeting_sim.py` (MEETING_SPEC §11.24): the counts in its report. The end-to-end run against the real
backend with fake models is a CI step (`python scripts/meeting_sim.py --fake --strict`)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]


def sim() -> Any:  # the script, loaded as a module
    spec = importlib.util.spec_from_file_location("meeting_sim", ROOT / "scripts" / "meeting_sim.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["meeting_sim"] = module
    spec.loader.exec_module(module)
    return module


def test_the_report_counts_loops_filler_and_new_runs_in_a_meeting(tmp_path: Path) -> None:
    m = sim()
    meeting = m.Meeting("dubai_5dec", 1)
    lines = [
        ("advisor", "Our objective: Should we open an office in Dubai? Let's hear from each of you."),
        ("advisor", "Sure, I'll hand over to Devil's Advocate."),
        ("devils_advocate", "The office costs more than planned because rents keep rising."),
        ("devils_advocate", "The office costs more than planned because rents keep rising."),  # twice in a row
        ("advisor", "Sure, I'll hand over to Devil's Advocate."),  # asked again: not a loop
        ("advisor", "So the question is whether to hire. Want a deeper look? I can have the team work on it."),
        ("advisor", "The answer is ready. Want me to go on?"),
        ("advisor", "Thank you, everyone."),
        ("advisor", "Team: Market Scout."),  # after the meeting closed: not inside it
    ]
    for n, (who, text) in enumerate(lines):
        meeting.heard.append(m.Heard(float(n), who, text, float(n), float(n)))
    meeting.meeting_open.append((0, 7))
    assert meeting.loops() == ["twice in a row: The office costs more than planned because rents keep rising."]
    assert meeting.filler() == ["The answer is ready. Want me to go on?"]
    assert len(meeting.new_runs()) == 1 and "deeper look" in meeting.new_runs()[0]
    assert meeting.after_close() == ["advisor: Team: Market Scout."]  # §11.43: nothing after "Thank you, everyone."
    assert meeting.caveats() == []  # a whole line again is a loop, not a repeated caveat
    text, failures = m.report([meeting], "test", tmp_path)
    assert "| 1 | dubai_5dec | 0 | 1 | 0 | 1 | 1 | 0 | 0 | 0 | 1 |" in text and failures == 4
    assert "Totals: turn errors 0, recoveries 0, loops 1" in text


def test_the_report_fails_on_a_recovered_turn_and_on_errors_in_the_backend_log(tmp_path: Path) -> None:
    """F117/F118: a turn that failed inside the backend fails --strict, even when the Advisor recovered it."""
    m = sim()
    meeting = m.Meeting("dubai_5dec", 1)
    meeting.heard.append(m.Heard(0.0, "advisor", "Sorry, I lost my thread for a moment. Could you say that again?", 0))
    log = tmp_path / "backend.log"
    failed = "07:01 | WARNING | The memory layer failed; the turn goes on without it: 'str'"
    log.write_text(f"{failed}\nok\n", encoding="utf-8")
    text, failures = m.report([meeting], "test", tmp_path, m.log_errors(log))
    assert failures == 2 and "turn errors 1, recoveries 1" in text and "backend log: 07:01" in text


def test_the_fake_simulator_seeds_a_record_written_by_the_current_code(tmp_path: Path) -> None:
    import json

    folder = sim().seed_records(tmp_path)
    (record,) = folder.glob("*.json")
    data = json.loads(record.read_text(encoding="utf-8"))
    assert data["options"] and all(isinstance(o, str) for o in data["options"])  # the shape that crashed F117


def test_the_scripts_use_the_founders_phrases() -> None:
    m = sim()
    said = [s.say for s in m.SCRIPTS["dubai_5dec"]]
    assert said[:4] == [  # §11.31, B2b-fix item 2: she explores, sums it up and offers the deeper look (no re-confirm)
        "Should we open an office in Dubai?",
        "Our clients there keep asking for local support",
        "We'd want it running before March",
        "Yes",
    ]
    assert said[6:11] == [
        "I want to speak to Devil's Advocate",
        "Repeat what you said",
        "I want to speak to the Financial Analyst",
        "I want to hire five people in Dubai",
        "Devil's Advocate, your take?",
    ]
    assert m.main(["--list"]) == 0


def test_the_6_dec_messy_script_and_the_simulators_own_workspace(capsys: Any) -> None:
    m = sim()
    said = [s.say for s in m.SCRIPTS["messy_6dec"]]
    for phrase in (
        "You didn't take me to the boardroom",
        "speed to Prioritiser",
        "Can I restart the meeting?",
        "Bring back the same team",
    ):
        assert phrase in said
    assert any(s.then for s in m.SCRIPTS["messy_6dec"])  # two sentences with a short pause
    assert m.WORKSPACE != "default"
    with pytest.raises(SystemExit):  # --url would write into that backend's workspace (the founder's vault, 6 Dec)
        m.main(["--url", "http://127.0.0.1:9", "--fake"])
    assert "use-its-workspace" in capsys.readouterr().err


def test_an_acknowledgement_is_not_the_answer() -> None:
    m = sim()
    assert not m.answers(m.Heard(0.0, "prioritiser", "Let me look at that…", 0.0), "prioritiser")
    assert m.answers(m.Heard(0.0, "prioritiser", "Start with hiring.", 0.0), "prioritiser")
    assert not m.answers(m.Heard(0.0, "advisor", "Start with hiring.", 0.0), "prioritiser")


def test_the_6_dec_afternoon_script_covers_the_floor_items() -> None:
    m = sim()
    said = [s.say for s in m.SCRIPTS["floor_6dec_pm"]]
    for phrase in (
        "Can I get response from Financial Analyst?",  # §11.32
        "Can I have Devil's Advocate comment on that?",  # §11.32
        "I want Financial Analyst to answer my question",  # §11.32
        "I want to speak to the Prioritiser",  # §11.36
        "I'm thinking of hiring three people for my support team in Dubai",  # §11.37
        "Can I get the Perspective Lens for this meeting?",  # §11.40
        "I have a question",  # §11.35
    ):
        assert phrase in said
    assert "That's one for" in m.FILLER and "is waiting for a cloud model" in m.FILLER  # §11.37, §11.38


def test_an_agenda_line_heard_after_the_close_counts_even_if_it_arrived_first() -> None:
    """§11.43 (F125, 7 Dec): "Our objective: …" queued before "Close the meeting" but heard after the closing began."""
    m = sim()
    meeting = m.Meeting("f125_close_restart", 1)
    lines = [
        (2.0, "advisor", "Our objective: What should we decide about the hiring plan?"),
        (1.0, "advisor", "Thanks, let's close. Shall I write the memo, or keep this meeting open?"),
        (4.0, "advisor", "Writing the memo. Thank you, everyone."),
    ]
    for at, who, text in lines:
        meeting.heard.append(m.Heard(at, who, text, at + 0.5, at))
    meeting.turns = [(0.5, "Close the meeting"), (3.5, "Write the memo")]
    meeting.heard[0].got = 1.5  # sent after the closing began
    assert meeting.after_close() == ["advisor: Our objective: What should we decide about the hiring plan?"]
    # sent after the close but flushed by the client before it was heard (7 Dec, old code): still counted
    late = m.Heard(5.0, "advisor", "Do you agree with the findings, or should we look into something?", 5.5, 0.9)
    late.cut, late.cut_at = True, 3.5  # queued before the close, flushed only by the next owner turn
    meeting.heard.append(late)
    assert len(meeting.after_close()) == 2
    late.cut_at = 1.1  # flushed by the close itself: not counted
    assert len(meeting.after_close()) == 1


def test_a_reply_with_the_same_timestamp_as_the_owner_turn_is_the_reply() -> None:
    """Windows CI: `time.monotonic` ticks every ~15.6 ms there, so an instant reply ("Sure, I'm back.") could carry
    the owner turn's own timestamp. It is the reply, not "the line being heard", and the agenda after it is fine."""
    m = sim()
    meeting = m.Meeting("messy_6dec", 1)
    lines = [
        (1.0, 1.0, "advisor", "Our objective: Should we open an office in Dubai before March?"),
        (10.0, 10.0, "advisor", "Sure, I'm back. What shall we look at?"),
        (10.0, 12.0, "advisor", "Financial Analyst, what do we know?"),
    ]
    for got, at, who, text in lines:
        meeting.heard.append(m.Heard(at, who, text, at + 1.5, got))
    meeting.turns = [(0.5, "Good to go"), (10.0, "Back to the Advisor")]
    assert meeting.not_first() == []
    assert m.Meeting("x", 1).now() >= 0.0  # the simulator's own clock is the high-resolution one


def test_b1b_card_missing_counts_only_the_findings_round() -> None:
    """B1b item 7 (founder's --local run, 11 Dec: "card missing" 8): a follow-up answer, a point given and the
    challenge carry no card by design (F165 is the findings round); only a report with no card is counted."""
    m = sim()
    meeting = m.Meeting("b1_status", 1)
    lines = [
        ("advisor", "Market Scout, what do we know?", None),
        ("market_scout", "Rents in Dubai rose about a tenth this year.", None),  # a report with no card: counted
        ("advisor", "Market Scout, what would change that?", None),
        ("market_scout", "A cheaper free-zone office would change it.", None),
        ("advisor", "Prioritiser, you had a point?", None),
        ("prioritiser", "Hiring comes before the office lease.", None),
        ("advisor", "Now the challenge. Devil's Advocate?", None),
        ("devils_advocate", "The demand is not proven yet.", None),
        ("advisor", "Finance Analyst?", None),
        ("finance_analyst", "Runway is fourteen months.", {"headline": "Runway: 14 months"}),
    ]
    for n, (who, text, card) in enumerate(lines):
        meeting.heard.append(m.Heard(float(n), who, text, float(n), float(n), card=card))
    found = meeting.card_missing()
    assert len(found) == 1 and "market_scout" in found[0] and "Rents" in found[0], found


def test_b1d_waits_on_meaning_not_wording() -> None:
    """B1d item 11: "You want a deeper look?" is the line "Want a deeper look?" waits for."""
    m = sim()
    assert m.means("Want a deeper look?", "You want a deeper look? I can have the team work on it.")
    assert m.means(
        "Shall I write the memo, or keep this open for later?", "Should I write the memo or keep it open for later?"
    )
    assert m.means("Prioritiser here.", "Prioritiser here. Which part shall we look at?")
    assert not m.means("Want a deeper look?", "We could look deeper later.")  # a question waited for is a question
    assert not m.means("Want a deeper look?", "Want me to go on?")


def test_b1d_counts() -> None:
    """B1d item 11: the four counts of the founder's voice test on 383734f, each from his transcript."""
    m = sim()
    meeting = m.Meeting("b1d_room", 1)
    meeting.turns = [
        (1.0, "Financial Analyst, do you think we can spend that kind of money?"),
        (5.0, "I want Financial Analyst to respond"),
        (9.0, "Don't ask me that question again… tell me whether we have money or not."),
        (13.0, "Who would run the office?"),
        (17.0, "Can I talk to Devil's Advocate separately?"),
        (21.0, "Thanks."),
    ]
    lines = [
        (
            1.5,
            "advisor",
            "Sure, I'll hand over to the Financial Analyst. I'll hold the decision until you're back with me.",
        ),
        (5.5, "financial_analyst", "Financial Analyst here. Which numbers shall we look at?"),
        (9.5, "advisor", "That's a new question. Shall we finish Dubai first, or park it and start this one?"),
        (17.5, "devils_advocate", "Devil's Advocate here. What shall we look at?"),
        (21.5, "advisor", "You're welcome."),
    ]
    for got, who, text in lines:
        meeting.heard.append(m.Heard(got, who, text, got + 1.0, got))
    meeting.records = [
        (0.5, {"place": "meeting", "pending": ""}),
        (1.6, {"place": "one_to_one", "pending": ""}),
        (16.0, {"place": "meeting", "pending": ""}),
        (17.6, {"place": "one_to_one", "pending": ""}),  # asked for "separately": not counted
    ]
    assert len(meeting.separate_unasked()) == 1 and "spend that kind of money" in meeting.separate_unasked()[0]
    assert len(meeting.parked_unasked()) == 1 and "Don't ask me" in meeting.parked_unasked()[0]
    found = meeting.reintroduced()
    # "I want Financial Analyst to respond" and "Can I talk to Devil's Advocate separately?" each give the floor with
    # the owner's question before still pending ("Can I talk to ...?" asks for someone: it is no question itself)
    assert len(found) == 2 and "respond" in found[0] and "'Who would run the office?' pending" in found[1], found
    assert meeting.silent_turns() == ["'Who would run the office?': nothing heard"]
    assert {"separate one-to-one not asked for", "parked without asking", "agent re-introduced with a question pending",
            "owner turn with no reply"} <= set(m.ROUND2)  # fmt: skip


def test_b1d_counts_spare_a_real_new_question_a_tap_and_a_correction() -> None:
    """The fake run of all scripts: her offer for a real new question ("Should we open a shop in London?") is no
    parking; "Market Scout here." after a tap, before the question, is no re-introduction; "Understood." to a
    correction is hers to say."""
    m = sim()
    meeting = m.Meeting("b1d_room", 1)
    meeting.turns = [(1.0, "Should we open a shop in London?"), (5.0, "What about the rival firms?"),
                     (9.0, "Next time, make sure I get an answer directly.")]  # fmt: skip
    meeting.tapped = {1}
    for got, who, text in [
        (1.5, "advisor", "That's a new question. Shall we finish Dubai first, or park it and start this one?"),
        (5.1, "advisor", "Sure, I'll hand over to Market Scout."),
        (5.2, "market_scout", "Market Scout here. Which market shall I look at?"),
        (9.2, "advisor", "Understood."),
    ]:
        meeting.heard.append(m.Heard(got, who, text, got + 1.0, got))
    assert meeting.parked_unasked() == []
    assert meeting.reintroduced() == []
    assert meeting.advisor_answered() == []
    meeting.turns[0] = (1.0, "Don't ask me that question again. Tell me whether we have money.")
    assert len(meeting.parked_unasked()) == 1  # the same offer for a complaint is counted


def test_b1e_an_agents_reply_in_the_agenda_round_is_no_short_answer() -> None:
    """B1e: an agent named at the table answers there and the Advisor's agenda runs on; its "Nothing to add." to
    "Anything to add before I sum up?" is the round's reply, not a short answer to the owner (messy_6dec). A short
    answer to the owner still counts."""
    m = sim()
    meeting = m.Meeting("messy_6dec", 1)
    meeting.turns = [(1.0, "I want to speak to the Financial Analyst"), (9.0, "What is our runway?")]
    meeting.asked_agents = [(1.0, "financial_analyst"), (9.0, "financial_analyst")]
    lines = [
        (1.5, "financial_analyst", "From what I found: a full Dubai office is modelled at $30,000.00 up front."),
        (4.0, "advisor", "Anything to add before I sum up?"),
        (4.5, "financial_analyst", "Nothing to add."),
        (9.5, "financial_analyst", "OK."),
    ]
    for got, who, text in lines:
        meeting.heard.append(m.Heard(got, who, text, got + 1.0, got))
    assert meeting.short_answers() == ["financial_analyst: 'OK.'"]


def test_b1f_an_owner_question_whose_computed_answer_was_not_said_is_counted() -> None:
    """B1f (13 Dec, Groq: "None's late answer is not said: the floor is financial_analyst"): the backend's "dropped"
    notice of an agent's answer to the owner is counted unless the owner moved on (turned to another agent or the
    Advisor after asking, asked it something newer, stopped it, closed the meeting)."""
    m = sim()
    meeting = m.Meeting("b1f_room", 1)
    meeting.turns = [
        (1.0, "I want to get Prioritiser."),
        (3.0, "What should be our priority now?"),
        (20.0, "Devil's Advocate, what do you think?"),
    ]
    meeting.asked_agents = [(1.0, "prioritiser"), (3.0, "prioritiser"), (20.0, "devils_advocate")]
    meeting.dropped = [
        (12.0, {"type": "dropped", "agent": "prioritiser", "why": "moved_on"}),  # the floor reset, nobody moved on
        (13.0, {"type": "dropped", "agent": "", "why": ""}),  # a run with no speaker (the 13 Dec None)
        (14.0, {"type": "dropped", "agent": "prioritiser", "why": "superseded"}),  # asked something newer: fine
        (22.0, {"type": "dropped", "agent": "prioritiser", "why": "moved_on"}),  # the owner turned to the DA: fine
        (23.0, {"type": "dropped", "agent": "devils_advocate", "why": "closed"}),  # the meeting closed: fine
    ]
    found = meeting.answer_dropped()
    assert len(found) == 2, found
    assert "What should be our priority now?" in found[0] and "None" in found[1]
    assert "answer dropped" in m.ROUND2 and m.ROUND2["answer dropped"] == "answer_dropped"


def test_b1f_room_says_the_founders_lines_and_is_a_default_script() -> None:
    m = sim()
    said = [step.say for step in m.SCRIPTS["b1f_room"]]
    for line in [
        "I want to get Prioritiser.",
        "What should be our priority now?",
        "Yeah. What did it? Devil's Advocate to speak about this whatever financial analyst spoke now.",
        "I want Devil's Advocate's input on Financial Analyst points.",
        "Financial Analyst, what's your take on that?",
        "Prioritiser, what's your take on that?",
        "I want Financial Analyst to respond.",
        "Financial Analyst, do you think we have that kind of money to spend?",
        "to appoint a remote rep in Dubai?",
        "in January, 2027?",
        "Let's do local.",
    ]:
        assert line in said, line
    assert said.count("What should be our priority now?") == 2
    assert "b1f_room" in m.DEFAULT_SCRIPTS and "b1f_room" in m.SCRIPT_ENV
    cut = [step for step in m.SCRIPTS["b1f_room"] if step.cut]
    assert [s.say for s in cut] == ["Financial Analyst, do you think we have that kind of money to spend?",
                                    "to appoint a remote rep in Dubai?"]  # fmt: skip


def test_the_agent_the_owner_named_answers_him_even_right_after_the_agenda_line() -> None:
    """Windows CI (messy_6dec, also on 2249911): "speed to Prioritiser" said as the agenda's "Let's hear from each of
    you." was heard; the Prioritiser's line, with the turn's own timestamp, read as an agent called by the agenda
    ("the agenda went on first", "heard only"). The agent the owner named, speaking after his turn, answers him."""
    m = sim()
    meeting = m.Meeting("messy_6dec", 1)
    lines = [
        (1.0, 1.0, "advisor", "Our objective: Should we open an office in Dubai? Let's hear from each of you."),
        (21.1, 21.1, "prioritiser", "Prioritiser here. What shall I help you rank?"),
    ]
    for got, at, who, text in lines:
        meeting.heard.append(m.Heard(at, who, text, at + 1.5, got))
    meeting.turns = [(21.1, "speed to Prioritiser")]
    assert meeting.not_first() == []
    assert meeting.unanswered() == []
    meeting.turns = []  # nobody named: the agent after the agenda's call is called by it
    assert meeting._called(meeting.said(), 1)
