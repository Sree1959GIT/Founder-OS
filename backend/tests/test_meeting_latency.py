"""B4b hardening B3: scripts/measure_strata.py --meeting, which the founder runs: a meeting of ten sentences on Strata,
the first word of each answer and the longest silence. A small fake Strata here; no model, no network."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.fake_strata import MODEL

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import measure_strata
import meeting_latency as latency
import replay_meetings as replay
from meeting_latency import Sound, longest_silence


def test_silence_is_no_voice_and_no_piano() -> None:
    voice = [Sound(12.0, 14.0), Sound(14.0, 17.0), Sound(21.0, 22.0)]
    assert longest_silence(10.0, 23.0, voice, his=[]) == 4.0  # 17 to 21
    assert longest_silence(10.0, 23.0, [*voice, Sound(18.5, 21.0)], his=[]) == 2.0  # the piano in between
    assert longest_silence(10.0, 26.0, [Sound(11.0, 12.0)], his=[]) == 14.0  # nobody takes the floor back
    assert longest_silence(10.0, 26.0, [Sound(11.0, 12.0)], his=[12.0]) == 1.0  # she asked him: his time to think
    assert longest_silence(10.0, 26.0, [], his=[]) == 16.0  # nothing at all
    assert longest_silence(10.0, 26.0, [Sound(5.0, float("inf"))], his=[]) == 0.0  # the piano has not stopped


def test_a_slow_first_sound_a_silence_and_no_reply_are_each_named() -> None:
    row = replay.Row("meeting", "Yes", who="Meera", first_ms=900.0, answer_ms=5400.0)
    assert latency.faults(row, 1.0) == []  # the mark is for the first sound: "One moment." came after 0.9 s
    assert latency.faults(row, 3.2) == ["silence"]
    row.first_ms = 3600.0
    assert latency.faults(row, 2.9) == ["slow first sound"]
    assert latency.faults(replay.Row("meeting", "Yes", first_ms=900.0), 0.0) == ["no reply"]


def _say(text: str, turn: str | None, who: str = "advisor") -> str:
    return json.dumps({"type": "say", "speaker": who, "text": text, **({"turn": turn} if turn else {})})


async def test_a_turn_is_timed_on_the_reply_to_its_own_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    """1 Jan: turns 4 and 6 to 10 read 0.0 s: a late line of the turn before was taken as the reply."""
    player = latency.Listener("http://none", 0.3)
    monkeypatch.setattr(player, "threads", list)

    class Socket:
        async def send(self, _raw: str) -> None:
            player.take(_say("Two options so far.", "vt_before"))  # already on its way when he asked

            async def reply() -> None:
                player.take(json.dumps({"type": "heard", "id": "vt_this", "text": "George, can we afford it?"}))
                player.take(_say("And the third is not priced.", "vt_before"))
                await asyncio.sleep(0.5)
                player.take(_say("One moment.", "vt_this", "financial_analyst"))
                await asyncio.sleep(0.5)
                player.take(json.dumps({"type": "turn", "outcome": {}}))
                player.take(_say("It is not priced yet.", "vt_this", "financial_analyst"))

            self.task = asyncio.create_task(reply())

    row = await player.play(Socket(), "meeting", replay.Step("George, can we afford it?", "financial_analyst"), 20.0)
    assert row.said == "It is not priced yet." and row.who == "George" and row.faults == []
    assert row.first_ms is not None and 400 < row.first_ms < 900, row.first_ms
    assert row.answer_ms is not None and 900 < row.answer_ms < 1900, row.answer_ms


async def test_a_turn_without_a_reply_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    player = latency.Listener("http://none", 0.1)
    monkeypatch.setattr(player, "threads", list)

    class Socket:
        async def send(self, _raw: str) -> None:
            player.take(json.dumps({"type": "heard", "id": "vt_this", "text": "Yes"}))
            player.take(_say("And the third is not priced.", "vt_before"))

    row = await player.play(Socket(), "meeting", replay.Step("Yes", "advisor"), 1.0)
    assert row.answer_ms is None and "no reply" in latency.faults(row, 0.0)


def test_the_meeting_runs_and_writes_its_report(tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(latency, "SETTLE_S", 1.0)
    monkeypatch.setattr(latency, "LIMIT_S", 60.0)  # this computer may be busy: the marks are for the founder's PC
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never-shown-anywhere")
    server = replay.fake_strata()
    try:
        out = tmp_path / "out"
        code = measure_strata.main(["--meeting", "--url", server.url, "--model", MODEL, "--out", str(out)])
    finally:
        server.__exit__(None, None, None)
    said = capsys.readouterr().out
    report = (out / "report.md").read_text(encoding="utf-8")
    assert code == 0, said
    for number, step in enumerate(latency.TURNS, 1):
        assert f'{number}. "{step.say}"' in report, said
    replies = [float(x) for x in re.findall(r"first word of the reply (\d+\.\d) s", report)]
    assert len(replies) >= 10, report  # every sentence got a reply of its own
    assert "10 turns. Slowest first sound:" in report and "Longest silence:" in report and "PASS" in report
    assert len((out / "measurements.csv").read_text(encoding="utf-8").strip().splitlines()) == 11
    assert "sk-never" not in said + report
    said.encode("cp1252")  # the Windows console prints it


def test_without_strata_it_says_so(tmp_path: Path, capsys: Any) -> None:
    assert measure_strata.main(["--meeting", "--url", "http://127.0.0.1:9/v1", "--out", str(tmp_path / "x")]) == 2
    assert "Start Strata" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        measure_strata.main(["--meeting", "--soak", "5", "--out", str(tmp_path / "y")])
