"""B4-fix3: scripts/replay_meetings.py, which the founder runs on his PC before any voice test, runs from start to end
(with a small fake Strata), tells PASS from FAIL, and prints and writes no key."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import replay_meetings as replay


@pytest.mark.parametrize("part", list(replay.PARTS))
def test_a_part_runs_and_writes_its_report(part: str, tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never-shown-anywhere")
    memory = iter([{"process_gb": 2.4, "used_gb": 9.0, "total_gb": 12.0}, None])
    monkeypatch.setattr(replay, "graphics", lambda _url: next(memory))
    code = replay.main(["--fake", "--only", part, "--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    report = (tmp_path / "out" / "report.md").read_text(encoding="utf-8")
    assert code == 0, out
    for step in replay.PARTS[part]:
        assert f"| {part} | {step.say} |" in report
    assert "FAIL" not in out + report
    assert "Graphics memory at the start: FounderOS 2.40 GB, card 9.00 GB of 12.00 GB." in report
    assert "at the end: your FounderOS is not open" in report
    assert "sk-never" not in out + report
    if part == "priya":  # B4-fix7 F51: his yes started the team (the planner takes 4 s here), and it found something
        kept = [json.loads(p.read_text(encoding="utf-8")) for p in (tmp_path / "out" / "data").rglob("thr_*.json")]
        [cfo] = [t for t in kept if t["title"] == "Hire a part-time CFO"]
        assert cfo["status"] == "kept" and cfo["meetings"], cfo
        assert any(agent["found"] for agent in cfo["memory"].values()), cfo["memory"]
        assert any(agent["text"] for agent in cfo["result"]["agents"]), cfo["result"]


def _row(step: replay.Step, *lines: tuple[str, str]) -> replay.Row:
    row, player = replay.Row("x", step.say), replay.Player("http://none", 0.1)
    heard = [replay.Line(1.0 + i, who, text) for i, (who, text) in enumerate(lines)]
    player.judge(row, step, heard, player.answered(step, heard), 0.5)
    return row


def test_what_he_met_on_31_december_is_a_fail() -> None:
    priya = replay.Step("Do you have a recruitment manager?", "people_ops")
    assert _row(priya, ("advisor", "No."), ("people_ops", "No.")).faults == ["expected Priya"]
    assert _row(priya, ("people_ops", "Not today."), ("advisor", "Right.")).faults == ["Meera spoke too"]
    assert _row(priya).faults == ["no answer in time"]
    good = _row(priya, ("people_ops", "One moment."), ("people_ops", "We have none; I cover hiring."))
    assert good.faults == [] and good.who == "Priya" and (good.first_ms, good.answer_ms) == (500.0, 1500.0)
    meera = replay.Step("Meera, what are the options?", "advisor")
    assert _row(meera, ("advisor", "Hire 1 as asked: $11,423.62 a month.")).faults == [
        "cents were said (3.62)",
        'said "Hire 1 as asked"',
    ]
    wait = "This is going to take a while, should we continue?"
    assert _row(meera, ("advisor", wait)).faults == ["asked whether to continue"]
    music = ("advisor", "I'll play some light music.")
    assert _row(meera, music, music).faults == ["music at the wrong moment"]


def test_the_raised_hands_after_an_answer_are_right_and_out_of_turn_is_not() -> None:
    """B4-fix6 D2, F46, F47, F48: what the replay says about the round of raised hands, a spoken score, a junk recap."""
    george = replay.Step("George, can we afford it?", "financial_analyst")
    give = ("advisor", "Emma, your hand is up. Briefly, please: your point.", "hand_give")
    point = ("librarian", "We tried this in spring.", "hand_point")
    reply = ("advisor", "Thanks, Emma. That's good to know. Back to you, Sreedhar.", "hand_reply")
    answer = ("financial_analyst", "It isn't priced yet.", "")

    def judged(step: replay.Step, *lines: tuple[str, str, str]) -> list[str]:
        row, player = replay.Row("x", step.say), replay.Player("http://none", 0.1)
        heard = [replay.Line(1.0 + i, who, text, None, kind) for i, (who, text, kind) in enumerate(lines)]
        player.judge(row, step, heard, player.answered(step, heard), 0.5)
        return row.faults

    assert judged(george, answer, give, point, reply) == []
    assert judged(george, answer, point) == ["Emma spoke out of turn"]
    assert judged(george, answer, ("advisor", "The team leans to waiting.", "")) == ["Meera spoke too"]
    assert "a raised hand came before the answer" in judged(george, give, point, answer)
    assert judged(george, answer, ("financial_analyst", "Part-time comes first, 0.65.", "")) == [
        "cents were said (0.65)",
        "an internal score was said",
    ]
    junk = ("advisor", "Last time we found that i don't know; I'd need a note.", "")
    assert judged(replay.Step("Take that up", "advisor"), junk) == ['said "found that i don\'t"']


def test_park_it_im_asking_priya_expects_priya() -> None:
    steps = [
        s for part in replay.PARTS.values() for s in part if s.say == "Park it and start this one. I'm asking Priya"
    ]
    assert steps and all(s.who == "people_ops" for s in steps)


@pytest.mark.parametrize(
    ("line", "waits"),
    [
        ("Okay. I'm just coming in", True),  # 31 Dec evening: these two were taken as the whole answer
        ("Hold on a sec", True),
        ("Just a second, Sreedhar.", True),
        ("Give me a moment to think about that.", True),
        ("Right. Checking that now.", True),
        ("This will take a little while, Sreedhar; my colleagues are working on it.", True),
        ("Hold on, George says we can afford one from March.", False),
        ("A part-time CFO is a second pair of eyes on the cash.", False),
        ("Your runway is about ten months.", False),
        ("Okay.", False),
    ],
)
def test_a_holding_line_is_not_the_answer(line: str, waits: bool) -> None:
    assert replay.holding(line) is waits


def test_two_waiting_lines_in_one_wait_are_a_fail() -> None:
    priya = replay.Step("Do you have a recruitment manager?", "people_ops")
    row = _row(
        priya, ("advisor", "One moment."), ("people_ops", "I'm just coming in."), ("people_ops", "We have none.")
    )
    assert row.faults == ["more than one waiting line"]


async def test_the_answer_is_waited_for_past_the_holding_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    """31 Dec evening: four lines were marked "did not get there in time" while the answer was on its way."""
    import asyncio
    import json

    player = replay.Player("http://none", 0.1)
    monkeypatch.setattr(player, "threads", list)

    class Socket:
        async def send(self, _raw: str) -> None:
            async def answer() -> None:
                player.take(json.dumps({"type": "turn", "outcome": {}}))
                player.take(json.dumps({"type": "say", "speaker": "people_ops", "text": "Okay. I'm just coming in"}))
                await asyncio.sleep(1.0)  # far longer than the quiet moment that ends an answer
                player.take(
                    json.dumps({"type": "say", "speaker": "people_ops", "text": "We have none; I cover hiring."})
                )

            self.task = asyncio.create_task(answer())

    row = await player.play(Socket(), "priya", replay.Step("Do you have a recruitment manager?", "people_ops"), 30.0)
    assert row.faults == [] and row.said == "We have none; I cover hiring."
    assert row.first_ms is not None and row.answer_ms is not None and row.answer_ms - row.first_ms > 900


# --- B4-fix5: what the founder's run of 1 January marked wrongly ---------------------------------------------------
def test_the_selected_seat_is_the_right_one_to_answer() -> None:
    """Founder answer 3: with Priya selected, "What are the options?" is hers, with the meeting's options."""
    options = next(s for s in replay.PARTS["priya"] if s.say == "What are the options?")
    player = replay.Player("http://none", 0.1)
    assert player.expected(options).who == "advisor"
    player.selected = "people_ops"
    step = player.expected(options)
    assert step.who == "people_ops"
    assert _row(step, ("people_ops", "So far we have three options. A part-time CFO, not priced yet.")).faults == []
    assert _row(step, ("people_ops", "Your question is open-ended. What decision?")).faults == ["wrong words"]
    assert _row(step, ("advisor", "So far we have three options.")).faults == [
        "the one asked did not answer",
        "expected Priya",
    ]


def test_yes_to_pick_it_up_or_something_new_picks_it_up() -> None:
    first, yes, fine = replay.CFO
    player = replay.Player("http://none", 0.1)
    ask = "Hire a part-time CFO is still open from before. Pick that up, or is this new?"
    assert _row(first, ("advisor", ask)).faults == [] and replay.PICK_UP.search(ask)
    player.asked_to_pick = True
    picked = player.expected(yes)
    assert _row(picked, ("advisor", "Back to Hire a part-time CFO: the team leans towards waiting.")).faults == []
    player.asked_to_pick = False
    after = player.expected(fine)
    assert after.new_threads == 0 and _row(after, ("advisor", "Good. George, the cost?")).faults == []
    assert player.expected(fine) == fine  # only the line right after it
    player.asked_to_pick = False
    assert player.expected(yes) == yes  # "Yes" to her offer of the team


def test_too_late_and_wrong_words_are_two_things() -> None:
    close = replay.Step("Close the meeting", "advisor", until="(?i)write the memo")
    row, player = replay.Row("x", close.say), replay.Player("http://none", 0.1)
    heard = [replay.Line(1.0, "advisor", "Okay, we'll leave it there.")]
    player.judge(row, close, heard, False, 0.5)
    assert row.faults == ["wrong words"]
    late = replay.Row("x", close.say)
    player.judge(late, close, heard, False, 0.5, timed_out=True)
    assert late.faults == ["she did not get there in time"]


async def test_wrong_words_are_not_waited_for_to_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import time

    monkeypatch.setattr(replay, "QUIET_S", 0.5)
    player = replay.Player("http://none", 0.1)
    monkeypatch.setattr(player, "threads", list)

    class Socket:
        async def send(self, _raw: str) -> None:
            player.take(json.dumps({"type": "turn", "outcome": {}}))
            player.take(json.dumps({"type": "say", "speaker": "advisor", "text": "Okay, we'll leave it there."}))

    began = time.perf_counter()
    row = await player.play(Socket(), "close", replay.Step("Close the meeting", "advisor", until="memo"), 30.0)
    assert row.faults == ["wrong words"] and time.perf_counter() - began < 5


async def test_a_card_that_is_not_on_home_is_said_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing was pressed, so "no answer" said nothing about FounderOS."""
    player = replay.Player("http://none", 0.1)
    monkeypatch.setattr(player, "threads", lambda: [{"id": "t1", "title": "Dubai office (3)"}])

    class Socket:
        async def send(self, _raw: str) -> None:
            return None

    row = await player.play(Socket(), "priya", replay.Step("Hire a part-time CFO", "advisor", card=True), 30.0)
    assert row.faults == ["no card 'Hire a part-time CFO' on Home (Dubai office (3))"]
