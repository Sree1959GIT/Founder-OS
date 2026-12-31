"""B4-fix3: scripts/replay_meetings.py, which the founder runs on his PC before any voice test, runs from start to end
(with a small fake Strata), tells PASS from FAIL, and prints and writes no key."""

from __future__ import annotations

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
