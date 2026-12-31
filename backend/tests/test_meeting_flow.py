"""B4b hardening B2: 50 randomised meetings, a fixed seed each, and no rule broken in any of them. A failure prints the
last moves before it; the same seed plays the same meeting again."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from tests.meeting_flow import play
from tests.test_m7g2b import finance as finance_fixture

finance = finance_fixture


@pytest.mark.parametrize("seed", range(int(os.environ.get("MEETING_SEEDS", "50"))))
def test_a_long_meeting_breaks_no_rule(
    seed: int, finance: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ear = play(seed, finance, tmp_path / "threads", monkeypatch)
    assert not ear.faults, f"{len(ear.faults)} fault(s) in meeting {seed}:\n" + "\n".join(ear.faults[:3])
    assert len(ear.lines) >= 10, ear.trace
