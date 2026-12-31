"""results.json to RESULTS.md: tables, the machine, what was skipped and why, and the verdict on the founder's PC."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from logic import EOT_SAVING_MS, STT_SAVING_MS, eot_passes, stt_passes
from measure import FIXED_1200, SMART_200, SMART_400

SOURCES = {"synthetic": "Kokoro voices", "founder": "your recordings"}


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    def cell(value: Any) -> str:
        return "-" if value is None else str(value).replace("|", "/").replace("\n", " ")

    return [
        "| " + " | ".join(head) + " |",
        "|" + "---|" * len(head),
        *("| " + " | ".join(cell(v) for v in row) + " |" for row in rows),
        "",
    ]


def _ms(value: float | None) -> str | None:
    return None if value is None else f"{value:.0f} ms"


def verdict(results: dict[str, Any]) -> list[str]:
    """The rules in SPEC.md. Only the founder's PC can answer them; anything not measured stays undecided."""
    if not results["machine"]["founder_pc"]:
        return ["**No verdict here.** This is not the founder's PC. Run `run.bat` there to get one."]
    out: list[str] = []
    good: list[str] = []
    open_questions = False

    eot = results["eot"]["rows"]
    own = any(r["source"] == "founder" for r in eot)
    if not eot:
        open_questions = True
        out.append("- End of turn: undecided, the test did not run.")
    by = {(r["source"], r["policy"]): r for r in eot}
    for name in (SMART_200, SMART_400) if eot else ():
        source = "founder" if own else "synthetic"  # his own voice decides; Kokoro's is only shown beside it
        row = by[source, name]
        passed = eot_passes(by[source, FIXED_1200], row)
        text = f"- {name}: {'meets' if passed else 'does not meet'} the rule on {SOURCES[source]} "
        text += f"({row['cut_lines']} of {row['clips']} lines cut off)"
        if own and ("synthetic", name) in by:
            other = by["synthetic", name]
            text += f"; on Kokoro voices it cut off {other['cut_lines']} of {other['clips']}"
        out.append(text + ".")
        if not own:
            open_questions = True
            out.append("  Record your own lines to decide.")
        elif passed:
            good.append(name)

    stt = {r["key"]: r for r in results["stt"]["rows"] if r["source"] == "founder"}
    gpu = stt.pop("small.en-gpu", None)
    if gpu is None or not stt:
        open_questions = True
        lacking = "small.en on the GPU" if gpu is None else "a CPU recogniser"
        out.append(f"- Speech to text: undecided, there is no result for {lacking} on your own recordings.")
    else:
        for row in stt.values():
            passed = stt_passes(gpu, row)
            text = f"- {row['label']}: {'meets' if passed else 'does not meet'} the rule on your recordings"
            if passed and not row["licence_ok"]:
                text += f", but its licence ({row['licence']}) is not on the allowed list, so it does not count"
            elif passed:
                good.append(row["label"])
            out.append(text + ".")
    if good:
        head = f"**Worth taking into the app later:** {'; '.join(good)}."
        if any(g.startswith("Smart Turn") for g in good):
            head += " Few lines were recorded, so try more before building on it."
            head += " Smart Turn's licence (BSD-2-Clause) is not on the brief's list: that needs your yes first."
    elif open_questions:
        head = "**Undecided.** Something the rules need was not measured (see below)."
    else:
        head = "**Drop it and delete the branch.** Nothing met the rules."
    return [head, "", *out]


def render(results: dict[str, Any]) -> str:
    m = results["machine"]
    out = ["# Voice sidecar experiment: results", ""]
    if not m["founder_pc"]:
        out += ["> **Not the founder's PC.** Timings below are from another machine. They do not predict his.", ""]
    out += ["## Verdict", "", *verdict(results), "",
            f"Rules: end of turn saves at least {EOT_SAVING_MS} ms at p50 with no more cut-offs than the fixed "
            f"1200 ms; or a CPU recogniser is at least {STT_SAVING_MS} ms faster to final text than small.en on the "
            "GPU with no worse word error rate on the founder's own recordings.", ""]  # fmt: skip
    out += ["## Machine", "", *_table(["", ""], [
        ["When", results["when"]], ["System", m["system"]], ["Processor", f"{m['cpu']} ({m['threads']} threads)"],
        ["Memory", f"{m['ram_gb']} GB"], ["GPU", m["gpu"] or "none found"], ["Python", m["python"]],
        ["Threads given to each recogniser", results["options"]["threads"]],
        ["Test audio", results["options"]["audio"]],
    ])]  # fmt: skip

    out += ["## 1. End of turn", ""]
    rows = results["eot"]["rows"]
    if rows:
        out += ["Wait = from the last speech frame to the moment the turn is called over, model time included. "
                "A cut-off line = the turn was called over while the speaker still had words to come.", ""]  # fmt: skip
        out += _table(
            ["Audio", "Policy", "Wait p50", "Wait p95", "Lines cut off", "Whole sentences only: p50", "p95"],
            [[SOURCES[r["source"]], r["policy"], _ms(r["wait_p50"]), _ms(r["wait_p95"]),
              f"{r['cut_lines']} of {r['clips']} ({r['cut_paused']} of {r['paused_clips']} with a pause)",
              _ms(r["whole_p50"]), _ms(r["whole_p95"])] for r in rows],
        )  # fmt: skip
        out += ["How often Smart Turn itself was right:", ""]
        out += _table(
            ["Audio", "Policy", "Real ends called finished", "Mid-sentence pauses called unfinished",
             "Model time p50", "p95"],
            [[SOURCES[r["source"]], r["policy"], f"{r['ends_right']} of {r['ends_asked']}",
              f"{r['pauses_right']} of {r['pauses_asked']}", _ms(r["model_p50"]), _ms(r["model_p95"])]
             for r in rows if r["ends_asked"] or r["pauses_asked"]],
        )  # fmt: skip
        for name in (SMART_200, SMART_400):
            cut = [t for t in results["eot"]["turns"] if t["policies"][name]["cut_offs"]]
            if cut:
                said = dict.fromkeys(t["text"] or t["clip"] for t in cut)
                out += [f"Lines cut off: {name}", ""]
                out += [f"- {line}" for line in said] + [""]
    else:
        out += ["Not run (see below).", ""]

    out += ["## 2. Speech to text", ""]
    rows = results["stt"]["rows"]
    if rows:
        out += ["The turn is called over 192 ms after the last word (the earliest a Smart Turn check could do it). "
                "\"After the signal\" is what the recogniser adds. The app's end-of-turn wait comes on top and is the "
                "same for all of them.", ""]  # fmt: skip
        out += _table(
            ["Audio", "Recogniser", "Final text after the signal p50", "p95", "From end of speech p50",
             "Word error rate", "Lines all right", "Names, terms, figures missed", "Licence"],
            [[SOURCES[r["source"]], r["label"], _ms(r["final_p50"]), _ms(r["final_p95"]), _ms(r["final_p50"] + 192),
              None if r["wer"] is None else f"{r['wer']} %", f"{r['right']} of {r['clips']}",
              f"{r['domain_missed']} of {r['domain']}",
              r["licence"] + ("" if r["licence_ok"] else " (not on the allowed list)")] for r in rows],
        )  # fmt: skip
        seen = {r["key"]: r for r in rows}.values()
        out += _table(
            ["Recogniser", "CPU during a turn (100 % = one core)", "Share of the whole processor", "RAM added", "Load"],
            [[r["label"], f"{r['cpu_core_pct']} %", f"{r['cpu_pc_pct']} %", f"{r['ram_mb']} MB", f"{r['load_s']} s"]
             for r in seen],
        )  # fmt: skip
        for key, r in {r["key"]: r for r in rows}.items():
            wrong = [t for t in results["stt"]["turns"][key] if t["domain_missed"]][:8]
            if wrong:
                out += [f"{r['label']}, examples of missed names, terms or figures:", ""]
                out += [f"- \"{t['text']}\" heard as \"{t['heard']}\" (missed: {', '.join(t['domain_missed'])})"
                        for t in wrong] + [""]  # fmt: skip
    else:
        out += ["Not run (see below).", ""]

    out += ["## 3. Kokoro: time to first audio", ""]
    if results["tts"]["rows"]:
        out += _table(
            ["Where", "Whole first sentence p50", "p95", "First clause p50", "p95"],
            [[r["where"], _ms(r["sentence"]["p50"]), _ms(r["sentence"]["p95"]), _ms(r["clause"]["p50"]),
              _ms(r["clause"]["p95"])] for r in results["tts"]["rows"]],
        )  # fmt: skip
        out += ["The app already speaks a sentence of more than 60 characters clause by clause "
                "(`speech_chunks` in `app/voice/tts.py`), so \"first clause\" is what happens today, not a saving.",
                ""]  # fmt: skip
    else:
        out += ["Not run (see below).", ""]

    out += ["## Not run, and why", ""]
    out += [f"- {s['what']}: {s['reason']}" for s in results["skipped"]] or ["- Nothing was skipped."]
    out += ["", "## Models and licences", ""]
    out += _table(
        ["Model", "Licence", "On the allowed list (Apache-2.0, MIT, CC-BY-4.0)", "Where the licence was read"],
        [[x["name"], x["licence"], "yes" if x["allowed"] else "**no**", x["licence_source"]]
         for x in results["models"]],
    )  # fmt: skip
    out += ["## How to read this", "", *(f"- {n}" for n in results["notes"]), ""]
    return "\n".join(out)
