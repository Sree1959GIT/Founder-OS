"""B4b hardening B3: scripts/measure_strata.py --meeting, which the founder runs: a meeting of ten sentences on Strata,
the first word of each answer and the longest silence. A small fake Strata here; no model, no network."""

from __future__ import annotations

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


def test_a_slow_answer_and_a_silence_are_each_named() -> None:
    row = replay.Row("meeting", "Yes", who="Meera", first_ms=900.0, answer_ms=3400.0)
    assert latency.faults(row, 1.0) == ["slow answer"]  # "One moment." after 0.9 s is not the answer
    assert latency.faults(row, 3.2) == ["slow answer", "silence"]
    row.answer_ms = 1100.0
    assert latency.faults(row, 2.9) == []
    assert latency.faults(replay.Row("meeting", "Yes"), 0.0) == ["no answer"]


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
    assert "10 turns. Slowest first word:" in report and "Longest silence:" in report and "PASS" in report
    assert len((out / "measurements.csv").read_text(encoding="utf-8").strip().splitlines()) == 11
    assert "sk-never" not in said + report
    said.encode("cp1252")  # the Windows console prints it


def test_without_strata_it_says_so(tmp_path: Path, capsys: Any) -> None:
    assert measure_strata.main(["--meeting", "--url", "http://127.0.0.1:9/v1", "--out", str(tmp_path / "x")]) == 2
    assert "Start Strata" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        measure_strata.main(["--meeting", "--soak", "5", "--out", str(tmp_path / "y")])
