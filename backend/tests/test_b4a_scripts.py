"""B4a: the founder's scripts on Strata (`--provider strata`), and the measurements, against the fake server only."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from app.config import PROJECT_ROOT
from app.conversation.intent_eval import evaluate
from app.evals import strata_measure
from app.evals.strata_measure import Measure, Plan, Shot
from app.llm.local_openai import LocalOpenAIProvider
from tests.fake_strata import MODEL, FakeStrata

SMALL = Plan(
    repeats=2, prompt_words=60, speed_tokens=20, deep_tokens=30, live_tokens=5, live_lines=4, live_gap_s=(0.0, 0.02),
    calibration_s=3.0, probe_gap_s=0.0, cancels=2, soak_minutes=4, minute_s=0.3, soak_gap_s=(0.0, 0.02),
    deep_every_s=0.2, good_s=0.1, line_s=0.01,
)  # fmt: skip
WORDS = "one two three four five six seven eight nine ten " * 5


def script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def measure(server: FakeStrata, out: Path, gpu: Any = lambda: 10.5, plan: Plan = SMALL, model: str = MODEL) -> Measure:
    return Measure(LocalOpenAIProvider(server.url, model), out, plan, gpu=gpu, say=lambda _: None)


def rows(m: Measure) -> list[dict[str, str]]:
    with m.csv.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


# --- the measurements -----------------------------------------------------------------------------------------------
async def test_a_healthy_server_passes_every_test_and_the_report_is_short(tmp_path: Path) -> None:
    # A busy CI machine adds a few tenths of a second to any answer (Windows, 24 Dec: not steady within 0.1 s for 3 s):
    # the warm-up here is far above what counts as quick, quick is far above that noise, and there is time to get there
    plan = replace(SMALL, good_s=0.5, calibration_s=60.0, live_limit_s=10.0)
    with FakeStrata(reply=WORDS, slow_calls=3, slow_s=1.2, cold_s=0.02, token_s=0.002) as server:
        m = measure(server, tmp_path, plan=plan)
        await m.run()
    results = {v.test: v.passed for v in m.verdicts}
    # Whether the long test's four "minutes" of 0.3 s are alike within 20% is the machine's timer, not the server
    # (Windows, 24 Dec): that verdict is tested with set times below
    assert results.pop("soak") is not None and "Errors: 0." in m.verdicts[-1].lines[-1]
    assert results == {"calibration": True, "features": None, "speed": True, "cancel": True, "two": True}
    report = m.report({"Model": MODEL, "GPU": "a test card"})
    assert (tmp_path / "report.md").read_text(encoding="utf-8") == report
    assert len(report.splitlines()) < 40
    assert "LOCAL_LLM_TOOLS=native" in report and "LOCAL_LLM_JSON=schema" in report
    assert "Use 1 slot." in report
    found = rows(m)
    assert list(found[0]) == strata_measure.COLUMNS
    assert {r["test"] for r in found} == set(strata_measure.TESTS)
    slow = [float(r["first_word_s"]) for r in found if r["test"] == "calibration"]
    assert slow[0] >= 1.2 and slow[-1] <= 0.5  # the warm-up is in the table
    assert [r["item"] for r in found if r["item"].startswith("minute")] == [f"minute {i}" for i in range(1, 5)]
    assert all(b["chat_template_kwargs"] == {"enable_thinking": False} for b in server.requests)
    assert all("max_tokens" in b for b in server.requests)
    assert not any("authorization" in h for h in server.headers)


async def test_what_the_server_does_not_honour_stays_in_the_prompt(tmp_path: Path) -> None:
    reply = "<think>let me see</think> Rain falls."
    with FakeStrata(reply=reply, native_tools=False, schema=False, logprobs=False) as server:
        m = measure(server, tmp_path)
        await m.run(("features",))
    assert m.settings == {"LOCAL_LLM_TOOLS": "prompt", "LOCAL_LLM_JSON": "prompt"}
    assert m.verdicts[0].lines[0].startswith("tools: no; schema: no; probabilities: no; thinking off: no")
    assert m.thinking > 0


async def test_a_server_that_a_cut_does_not_free_fails_the_live_line(tmp_path: Path) -> None:
    """The live line cuts the long job (B4-fix1), but the server goes on working on it: over the limit."""
    # (the job has 0.6 s to reach the server before the first line cuts it: a line that comes earlier has no wait)
    plan = replace(SMALL, beside_limit_s=1.0, live_lines=3, live_gap_s=(0.6, 0.7))
    with FakeStrata(reply=WORDS, token_s=0.05, one_at_a_time=True, free_s=2.0) as server:
        m = measure(server, tmp_path, plan=plan)
        await m.run(("two",))
    assert m.verdicts[0].passed is False
    assert "Use 1 slot." in m.verdicts[0].lines[-1]


async def test_too_much_graphics_memory_fails_two_at_once(tmp_path: Path) -> None:
    with FakeStrata(reply=WORDS, token_s=0.001) as server:
        m = measure(server, tmp_path, gpu=lambda: 11.9)
        await m.run(("two",))
    assert m.verdicts[0].passed is False


async def test_memory_that_grows_fails_the_long_test(tmp_path: Path) -> None:
    used = iter([10.0 + 0.2 * i for i in range(500)])
    with FakeStrata(reply=WORDS) as server:
        m = measure(server, tmp_path, gpu=lambda: next(used))
        await m.run(("soak",))
    assert m.verdicts[0].passed is False


@pytest.mark.parametrize(
    ("first_s", "per_s", "passed"),
    [
        (lambda n: 0.30, lambda n: 50.0, True),  # the same from start to end
        (lambda n: 0.30 + 0.05 * (n % 2), lambda n: 50.0 - 4 * (n % 2), True),  # up and down, no trend
        (lambda n: 0.30 if n < 10 else 0.50, lambda n: 50.0, False),  # the first word comes later and later
        (lambda n: 0.30, lambda n: 50.0 if n < 10 else 35.0, False),  # it writes more slowly
    ],
)
async def test_the_long_test_passes_only_a_server_that_stays_as_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_s: Any, per_s: Any, passed: bool
) -> None:
    """Twenty answers with set times over four "minutes" on a clock of its own: nothing depends on this machine."""
    server = FakeStrata()  # never started: the answers are set below
    server.url = "http://127.0.0.1:9/v1"
    m = measure(server, tmp_path, plan=replace(SMALL, minute_s=60.0, soak_gap_s=(0.0, 0.0), deep_every_s=1e6))
    now = [0.0]
    count = iter(range(1000))

    async def answer(*_args: Any, **_kwargs: Any) -> Shot:
        n = next(count)
        now[0] += 12.0  # five answers a minute
        return Shot(first_s=first_s(n), total_s=first_s(n) + 40 / per_s(n), tokens=41, text="fine")

    monkeypatch.setattr(m, "ask", answer)
    monkeypatch.setattr(strata_measure, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    await m.soak()
    assert m.verdicts[0].passed is passed, m.verdicts[0].lines
    assert next(count) == 20


async def test_a_server_that_stops_is_a_result_not_a_crash(tmp_path: Path) -> None:
    with FakeStrata(reply=WORDS) as server:
        m = measure(server, tmp_path)
        server.models = ["something-else"]
        await m.speed()
        await m.cancel()
        await m.calibration()
    assert [v.passed for v in m.verdicts] == [False, False, False]
    assert "not loaded" in rows(m)[0]["note"]


def test_the_script_measures_another_model(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The second PC: a smaller Qwen on Strata."""
    measure_script = script("measure_strata")
    small = "qwen4-8b-q4_k_m"
    with FakeStrata(model=small, reply=WORDS) as server:
        given = ["--url", server.url, "--model", small, "--only", "features", "--out", str(tmp_path)]
        assert measure_script.main(given) == 0
        assert measure_script.main(["--url", server.url, "--only", "features", "--out", str(tmp_path / "b")]) == 2
    said = capsys.readouterr().out
    assert f"- Model: {small}" in (tmp_path / "report.md").read_text(encoding="utf-8")
    assert f"does not list {MODEL}. It lists: {small}" in said
    said.encode("cp1252")  # the Windows console prints it


def test_the_script_measures_only_this_computer(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        script("measure_strata").main(["--url", "http://192.168.1.5:47831/v1", "--out", str(tmp_path)])


# --- `--provider strata` in the other scripts -----------------------------------------------------------------------
def test_intent_eval_takes_strata_from_the_command_line() -> None:
    chosen = script("intent_eval").local_settings("strata", "http://127.0.0.1:9/v1", "qwen4-8b")
    assert (chosen.llm_provider, chosen.local_llm_url, chosen.local_llm_model) == (
        "strata", "http://127.0.0.1:9/v1", "qwen4-8b",
    )  # fmt: skip


async def test_intent_eval_counts_the_old_set_and_the_sure_mistakes() -> None:
    from app.conversation.intent import IntentRouter
    from app.llm.fake import FakeProvider

    sure = FakeProvider(default='{"action": "chat", "agent": "", "reply": "", "confidence": 0.9}')
    data = [
        {"text": "hello", "action": "chat"},
        {"text": "close it", "action": "close_meeting"},
        {"text": "hi there", "action": "chat", "b3fix3": True},
    ]
    report = await evaluate(IntentRouter(lambda: sure), data)
    assert (report.correct, report.total, report.old_correct, report.old_total) == (2, 3, 1, 2)
    assert (report.sure, report.sure_wrong) == (3, 1)
    said = "\n".join(report.lines())
    assert "the phrasings of 16 Dec: 1/2" in said and "3 answers, 1 wrong (33%)" in said


async def test_the_bakeoff_puts_strata_beside_qwen3() -> None:
    bakeoff = script("bakeoff_providers")
    with FakeStrata() as server:
        args = argparse.Namespace(
            models="qwen3:8b", provider="strata", strata_url=server.url, strata_model=MODEL,
            ollama_url="http://127.0.0.1:9", timeout=5.0,
        )  # fmt: skip
        assert bakeoff.models_of(args) == ["qwen3:8b", f"strata:{MODEL}"]
        agent, lane = bakeoff.local_providers(args, f"strata:{MODEL}")
        assert (agent.name, agent.model, agent.is_cloud) == ("strata", MODEL, False)
        row = await bakeoff.run_lane(lane)
    assert row.passed == len(row.replies)


def test_the_simulator_runs_on_strata_with_no_key_and_no_cloud() -> None:
    sim = script("meeting_sim")
    env = sim.local_env("strata", "qwen4-8b", "http://127.0.0.1:9/v1")
    assert (env["LLM_PROVIDER"], env["LOCAL_LLM_MODEL"]) == ("strata", "qwen4-8b")
    assert env["CLOUD_ALLOWED"] == "false" and all(env[k] == "" for k in env if k.endswith("_API_KEY"))
    assert sim.local_name(env) == "Strata qwen4-8b"
    assert sim.local_env() == sim.LOCAL_ONLY_ENV
    with pytest.raises(SystemExit):
        sim.main(["--fake", "--provider", "strata"])
