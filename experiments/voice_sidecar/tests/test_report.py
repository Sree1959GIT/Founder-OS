"""RESULTS.md and the verdict, from made-up results."""

import copy
import json

import bench
import models
import pytest
from measure import FIXED_1200, SMART_200, SMART_400
from report import render, verdict


def eot_row(source, policy, p50, cut):
    return {"source": source, "policy": policy, "clips": 12, "paused_clips": 6, "wait_p50": p50, "wait_p95": p50,
            "whole_p50": p50, "whole_p95": p50, "cut_lines": cut, "cut_paused": cut, "ends_right": 10,
            "ends_asked": 12, "pauses_right": 5, "pauses_asked": 6, "model_p50": 20.0, "model_p95": 30.0}  # fmt: skip


def stt_row(key, p50, wer, ok=True, source="founder"):
    return {"key": key, "label": key, "source": source, "clips": 12, "final_p50": p50, "final_p95": p50, "wer": wer,
            "right": 9, "domain": 10, "domain_missed": 1, "licence": "Apache-2.0" if ok else "Other", "licence_ok": ok,
            "cpu_core_pct": 50, "cpu_pc_pct": 2.1, "ram_mb": 300, "load_s": 1.0}  # fmt: skip


def results(founder_pc=True):
    return {
        "when": "today", "options": {"threads": 4, "audio": "72 lines"},
        "machine": {"founder_pc": founder_pc, "system": "Windows", "cpu": "i9", "threads": 32, "ram_gb": 96,
                    "gpu": "RTX 4080", "python": "3.12"},
        "eot": {"rows": [eot_row(s, p, ms, 0) for s in ("synthetic", "founder")
                         for p, ms in ((FIXED_1200, 1216), (SMART_200, 230), (SMART_400, 1216))], "turns": []},
        "stt": {"rows": [stt_row("zipformer", 40, 9.0), stt_row("small.en-gpu", 300, 5.0)],
                "turns": {"zipformer": [], "small.en-gpu": []}},
        "tts": {"rows": [{"where": "CPU", "sentence": {"p50": 900, "p95": 990}, "clause": {"p50": 300, "p95": 400}}]},
        "skipped": [{"what": "Kokoro on the GPU", "reason": "no driver"}],
        "models": [{"name": "M", "licence": "BSD-2-Clause", "allowed": False, "licence_source": "there"}],
        "notes": ["a note"],
    }  # fmt: skip


def test_the_report_has_the_tables_the_machine_and_what_was_skipped():
    text = render(results())
    for part in ("| your recordings | Fixed 1200 ms (the app today) | 1216 ms |", "40 ms", "RTX 4080",
                 "Kokoro on the GPU: no driver", "BSD-2-Clause", "0 of 12"):  # fmt: skip
        assert part in text
    assert "Not the founder's PC" not in text


def test_another_machine_is_labelled_and_gives_no_verdict():
    text = render(results(founder_pc=False))
    assert "Not the founder's PC" in text and "No verdict here" in text and "Drop it" not in text


def test_verdict_smart_turn_passes_and_its_licence_is_flagged():
    head, *rest = verdict(results())
    assert head.startswith("**Worth taking") and SMART_200 in head and SMART_400 not in head
    assert "BSD-2-Clause" in head
    assert any("zipformer: does not meet" in line for line in rest)


def test_the_founders_voice_decides_and_the_synthetic_cut_offs_are_shown():
    r = results()
    for row in r["eot"]["rows"]:
        if row["policy"] == SMART_200 and row["source"] == "synthetic":
            row["cut_lines"] = 7
    head, *rest = verdict(r)
    assert head.startswith("**Worth taking") and any("on Kokoro voices it cut off 7 of 12" in line for line in rest)


def test_verdict_drop_it():
    r = results()
    for row in r["eot"]["rows"]:
        if row["policy"] == SMART_200 and row["source"] == "founder":
            row["cut_lines"] = 1
    assert verdict(r)[0].startswith("**Drop it")


def test_verdict_does_not_count_a_model_with_the_wrong_licence():
    r = results()
    r["eot"]["rows"] = [x for x in r["eot"]["rows"] if x["policy"] != SMART_200]
    r["eot"]["rows"] += [eot_row(s, SMART_200, 1000, 0) for s in ("synthetic", "founder")]
    r["stt"]["rows"].append(stt_row("nemotron", 40, 4.0, ok=False))
    head, *rest = verdict(r)
    assert head.startswith("**Drop it") and any("does not count" in line for line in rest)


@pytest.mark.parametrize("gone", ["recordings", "gpu", "everything"])
def test_verdict_stays_undecided_when_something_was_not_measured(gone):
    r = copy.deepcopy(results())
    if gone == "recordings":
        r["eot"]["rows"] = [x for x in r["eot"]["rows"] if x["source"] == "synthetic"]
        r["stt"]["rows"] = [stt_row("zipformer", 40, 1.0, source="synthetic")]
    elif gone == "gpu":
        r["stt"]["rows"] = [stt_row("zipformer", 40, 1.0)]
        for row in r["eot"]["rows"]:
            row["cut_lines"] = 0 if row["policy"] == FIXED_1200 else 3
    else:
        r["eot"]["rows"], r["stt"]["rows"], r["tts"]["rows"] = [], [], []
    assert verdict(r)[0].startswith("**Undecided")
    render(r)


def test_a_job_that_cannot_run_says_why(monkeypatch, tmp_path):
    status = tmp_path / "status.json"
    monkeypatch.setattr(models, "STATUS", status)
    assert "no NVIDIA GPU" in bench.run_job("tts:cuda", ["kokoro"], True, 4, False)["reason"]
    assert "not downloaded" in bench.run_job("stt:base.en-cpu", ["base.en"], False, 4, False)["reason"]
    status.write_text(json.dumps({"base.en": {"ok": False, "reason": "403"}}), encoding="utf-8")
    assert "download failed: 403" in bench.run_job("stt:base.en-cpu", ["base.en"], False, 4, False)["reason"]


def test_a_worker_that_fails_reports_instead_of_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(bench, "PARTS", tmp_path)

    def broken(what, threads):
        raise OSError("cublas64_12.dll is not found")

    monkeypatch.setitem(bench.WORKERS, "stt", broken)
    assert bench.work("stt:small.en-gpu", 4) == 0
    part = json.loads((tmp_path / "stt_small.en-gpu.json").read_text(encoding="utf-8"))
    assert part == {"ok": False, "reason": "OSError: cublas64_12.dll is not found"}
