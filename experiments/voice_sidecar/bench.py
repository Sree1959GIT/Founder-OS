"""Run the three tests and write results/RESULTS.md and results/results.json.

    python bench.py                 everything that can run on this machine
    python bench.py --quick         each line in one voice instead of two (about half the time)
    python bench.py --only eot,tts  some of the tests (eot, stt, tts); the others are listed as not run

Each engine runs in its own process: its memory is measured cleanly, and one that crashes is reported as not run.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import common
import models
from common import HERE, PARTS, RESULTS

FOUNDER_GPU = "4080"
NOTES = [
    "Kokoro's voices are cleaner than a microphone, and they do not trail off the way a person does when thinking. "
    "Compare the rows with each other; only your own recordings say how well it works on your voice.",
    "In the synthetic lines the pause is quiet put between two separately spoken parts, 0.5 to 1.0 s long. Kokoro lets "
    "its voice settle before the quiet, and Smart Turn listens to the voice, not to the words. A person who stops to "
    "think often sounds different (a stretched word, an \"um\"), so your own recordings may come out better or worse.",
    "The Whisper rows get the app's vocabulary prompt, which contains some of the test phrases word for word "
    "(\"Should we open a Dubai office?\"). That favours Whisper on the synthetic lines and is how the app runs it. "
    "The sherpa-onnx recognisers get no vocabulary.",
    "Spelling style is not an error: \"twenty five lakh\" equals \"25 lakh\", and the word \"rupees\" is ignored "
    "because Whisper writes ₹. Every transcript goes through the app's own `corrected()` first.",
    "Each engine is tested alone. Running them together, or beside Qwen4 and the app, would be slower.",
    "The app may use medium.en on the GPU when 2.5 GB of video memory is free; the brief's baseline is small.en.",
]  # fmt: skip


def _run(command: list[str], timeout: float = 20) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def processor() -> str:
    if os.name == "nt":
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
    info = Path("/proc/cpuinfo")
    if info.is_file():
        for line in info.read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or "unknown"


def machine() -> dict[str, Any]:
    import psutil

    query = ["--query-gpu=name,memory.used,memory.total", "--format=csv,noheader"]
    gpu = _run([shutil.which("nvidia-smi") or "nvidia-smi", *query]).replace("\n", "; ")
    return {
        "system": platform.platform(), "cpu": processor(), "threads": os.cpu_count(),
        "ram_gb": round(psutil.virtual_memory().total / 2**30), "python": platform.python_version(),
        "gpu": f"{gpu} (name, memory in use before the test, total)" if gpu else "",
        "founder_pc": os.name == "nt" and FOUNDER_GPU in gpu,
    }  # fmt: skip


# --- Workers: one engine, one process ---------------------------------------------------------------------------------
def _clips() -> list[Any]:
    from clips import Clip

    return [Clip(**c) for c in json.loads((PARTS / "clips.json").read_text(encoding="utf-8"))]


def _progress(done: int, total: int) -> None:
    if done % 12 == 0 or done == total:
        print(f"    {done} of {total}", flush=True)


def work_eot(_: str, threads: int) -> dict[str, Any]:
    from engines import SmartTurn
    from measure import RealTime, end_of_turn

    from app.voice.vad import SileroVAD

    vad, smart, clips = SileroVAD(), SmartTurn(), _clips()
    turns = []
    for n, clip in enumerate(clips, 1):
        turns.append(end_of_turn(clip, vad, smart.probability, RealTime()))
        _progress(n, len(clips))
    return {"turns": turns}


def work_stt(key: str, threads: int) -> dict[str, Any]:
    import psutil
    from engines import STT_RUNS, build_stt
    from measure import RealTime, transcribe

    label, model, _ = STT_RUNS[key]
    import app.voice.domain  # noqa: F401  (loaded before the memory reading: it is not part of the engine)

    process = psutil.Process()
    before = process.memory_info().rss
    started = time.perf_counter()
    engine = build_stt(key, threads)
    load_s = time.perf_counter() - started
    clips = [c for c in _clips() if c.text]
    transcribe(clips[0], engine, RealTime())  # warm
    cpu = process.cpu_times()
    wall = time.perf_counter()
    turns, peak = [], 0
    for n, clip in enumerate(clips, 1):
        turns.append(transcribe(clip, engine, RealTime()))
        peak = max(peak, process.memory_info().rss)
        _progress(n, len(clips))
    wall = time.perf_counter() - wall
    after = process.cpu_times()
    busy = 100 * (after.user + after.system - cpu.user - cpu.system) / wall
    licence = models.BY_KEY[model]
    return {
        "turns": turns, "key": key, "label": label, "licence": licence.licence, "licence_ok": licence.candidate,
        "load_s": round(load_s, 1), "ram_mb": round((peak - before) / 2**20),
        "cpu_core_pct": round(busy), "cpu_pc_pct": round(busy / (os.cpu_count() or 1), 1),
    }  # fmt: skip


def work_tts(device: str, threads: int) -> dict[str, Any]:
    from lines import SPOKEN
    from measure import first_audio

    from app.voice.tts import KokoroTTS

    folder = common.MODELS / "kokoro"
    # The app gives Kokoro 8 threads; never more than the machine has.
    tts = KokoroTTS(folder / "kokoro-v1.0.onnx", folder / "voices-v1.0.bin", device=device,
                    threads=min(8, os.cpu_count() or 8))  # fmt: skip
    if tts.device != device:
        raise RuntimeError(tts.note or f"Kokoro did not start on {device}")
    first_audio(tts.synthesize, SPOKEN, 1)  # warm: the first run at each length is slower, above all on the GPU
    where = "GPU" if device == "cuda" else "CPU"
    return {"where": where, **first_audio(tts.synthesize, SPOKEN)}


WORKERS = {"eot": work_eot, "stt": work_stt, "tts": work_tts}


def work(job: str, threads: int) -> int:
    kind, _, what = job.partition(":")
    try:
        part = {"ok": True, **WORKERS[kind](what, threads)}
    except Exception as exc:
        part = {"ok": False, "reason": f"{type(exc).__name__}: {' '.join(str(exc).split())}"[:400]}
    _part(job).write_text(json.dumps(part, ensure_ascii=False), encoding="utf-8")
    return 0


# --- The run ----------------------------------------------------------------------------------------------------------
def _part(job: str) -> Path:
    return PARTS / (job.replace(":", "_") + ".json")


def gpu_python() -> Path | None:
    for path in (HERE / ".venv-gpu" / "Scripts" / "python.exe", HERE / ".venv-gpu" / "bin" / "python"):
        if path.is_file():
            return path
    return None


def run_job(job: str, needs: list[str], gpu: bool, threads: int, has_gpu: bool) -> dict[str, Any]:
    if gpu and not has_gpu:
        return {"ok": False, "reason": "no NVIDIA GPU on this machine"}
    if gpu and gpu_python() is None:
        return {"ok": False, "reason": "the GPU environment (.venv-gpu) is missing: its install failed or was not run"}
    for key in needs:
        if why := models.missing(key):
            return {"ok": False, "reason": why}
    print(f"  {job} ...", flush=True)
    _part(job).unlink(missing_ok=True)
    python = str(gpu_python()) if gpu else sys.executable
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"}  # what models.py fetched, and nothing else
    command = [python, str(HERE / "bench.py"), "--worker", job, "--threads", str(threads)]
    try:
        code = subprocess.run(command, env=env, timeout=3600).returncode
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "stopped after an hour"}
    if not _part(job).is_file():
        return {"ok": False, "reason": f"the process crashed (exit code {code})"}
    return json.loads(_part(job).read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--only", default="eot,stt,tts")
    parser.add_argument("--threads", type=int, default=4, help="CPU threads for each sherpa-onnx recogniser")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        return work(args.worker, args.threads)

    from clips import build, to_json
    from engines import STT_RUNS
    from measure import summarise_eot, summarise_stt
    from report import render

    wanted = set(args.only.split(","))
    PARTS.mkdir(parents=True, exist_ok=True)
    this = machine()
    skipped: list[dict[str, str]] = []
    results: dict[str, Any] = {
        "when": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"), "machine": this,
        "eot": {"rows": [], "turns": []}, "stt": {"rows": [], "turns": {}}, "tts": {"rows": []}, "notes": NOTES,
        "models": [{"name": m.name, "licence": m.licence, "allowed": m.candidate, "licence_source": m.licence_source}
                   for m in models.CATALOGUE if m.key != "kokoro_voices"],
    }  # fmt: skip

    kokoro_missing = models.missing("kokoro") or models.missing("kokoro_voices")
    clips: list[Any] = []
    if wanted & {"eot", "stt"}:
        print("Preparing the test audio ...", flush=True)
        try:
            clips, left_out = build(1 if args.quick else 2) if not kokoro_missing else build(0)
            skipped += [{"what": "A recording", "reason": reason} for reason in left_out]
        except Exception as exc:
            skipped.append({"what": "Test audio", "reason": f"{type(exc).__name__}: {exc}"})
        if kokoro_missing:
            skipped.append({"what": "Synthetic test lines", "reason": kokoro_missing})
    (PARTS / "clips.json").write_text(json.dumps(to_json(clips), ensure_ascii=False), encoding="utf-8")
    own = sum(c.source == "founder" for c in clips)
    results["options"] = {"threads": args.threads, "audio": f"{len(clips) - own} synthetic lines, {own} recordings"}
    if wanted & {"eot", "stt"} and not own:
        why = "no WAV files in recordings/ (record.py makes them)"
        skipped.append({"what": "The founder's own voice", "reason": why})

    jobs = [("eot", "End of turn", ["smart_turn"], False)]
    jobs += [(f"stt:{k}", label, [need], gpu) for k, (label, need, gpu) in STT_RUNS.items()]
    kokoro = ["kokoro", "kokoro_voices"]
    jobs += [("tts:cpu", "Kokoro on the CPU", kokoro, False), ("tts:cuda", "Kokoro on the GPU", kokoro, True)]
    for job, label, needs, gpu in jobs:
        kind = job.partition(":")[0]
        if kind not in wanted:
            part: dict[str, Any] = {"ok": False, "reason": "left out with --only"}
        elif (kind == "eot" and not clips) or (kind == "stt" and not any(c.text for c in clips)):
            part = {"ok": False, "reason": "there is no test audio"}
        else:
            part = run_job(job, needs, gpu, args.threads, bool(this["gpu"]))
        if not part["ok"]:
            skipped.append({"what": label, "reason": part["reason"]})
            print(f"  {label}: not run ({part['reason']})", flush=True)
        elif kind == "eot":
            results["eot"] = {"rows": summarise_eot(part["turns"]), "turns": part["turns"]}
        elif kind == "stt":
            turns = part.pop("turns")
            results["stt"]["turns"][part["key"]] = turns
            results["stt"]["rows"] += [{**part, **row} for row in summarise_stt(turns)]
        else:
            results["tts"]["rows"].append(part)
    results["skipped"] = skipped
    (RESULTS / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    (RESULTS / "RESULTS.md").write_text(render(results), encoding="utf-8")
    print(f"\nWritten: {RESULTS / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
