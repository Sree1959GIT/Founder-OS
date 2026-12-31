"""B4a (design section 8.2): measure Strata on this PC. Nothing cloud, no key, no company data.

    python scripts/measure_strata.py                     everything, with the 30-minute test (about 45 minutes)
    python scripts/measure_strata.py --quick             everything but the 30-minute test (about 10 minutes)
    python scripts/measure_strata.py --only calibration  right after Strata has loaded: how long until it is quick
    python scripts/measure_strata.py --only two          a live line beside a long job, which it cuts (live turn first)
    python scripts/measure_strata.py --soak 20           20 minutes of speaking, hearing and chat: does FounderOS keep
                                                         its graphics memory? FAIL when it grows by more than 200 MB
    python scripts/measure_strata.py --meeting           one meeting of ten sentences on Strata (about 10 minutes): how
                                                         long until the first word of each answer, and the longest
                                                         silence. FAIL when either is over 3 seconds
    python scripts/measure_strata.py --model <id>        another model that Strata serves (a smaller Qwen, a second PC)

Start FounderOS with run.bat first and then Strata, and leave both open: the graphics memory is then as in a meeting.
FounderOS sends one tiny prompt when Strata has loaded and nothing more until you speak, so it does not disturb this.

Writes data/strata_measure/<time>/measurements.csv (one row per answer, and per minute of the long test) and report.md
(short: paste it). Ctrl+C stops it and still writes the report. Changes no setting. --meeting starts a FounderOS of its
own with its own folder, as replay_meetings.py does: your discussions are not touched, and yours may stay open.
Exit code: 0 when it measured (also when a test fails its mark), 1 when --soak or --meeting fails, 2 when Strata, the
model or (for --soak) FounderOS is not there.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
from loguru import logger

from app.config import PROJECT_ROOT, Settings
from app.evals.strata_measure import TESTS, Measure, Plan, gpu_name
from app.evals.voice_soak import app_cycle
from app.llm.base import LLMError
from app.llm.local_openai import LocalAddressError, LocalOpenAIProvider


async def speech_soak(measure: Measure, app_url: str, minutes: int) -> None:
    """FounderOS must be open: its own process is what is measured."""
    async with httpx.AsyncClient(timeout=120.0, trust_env=False) as client:
        cycle = app_cycle(client, app_url)
        try:
            await cycle("advisor", "Ready.")
        except httpx.HTTPStatusError as exc:
            raise LLMError(f"FounderOS cannot speak: {exc.response.text[:200]}") from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"FounderOS does not answer at {app_url} ({type(exc).__name__}). Start run.bat.") from exc
        await measure.speech(cycle, minutes)


def meeting(measure: Measure, args: argparse.Namespace) -> None:
    """The meeting runs in a FounderOS of its own, over the same socket as the boardroom."""
    import meeting_latency

    asyncio.run(measure.run(()))  # Strata is there and lists the model, or it says so now
    try:
        meeting_latency.measure_meeting(measure, args.url, args.model)
    except (SystemExit, RuntimeError, OSError, httpx.HTTPError) as exc:
        raise LLMError(f"the meeting could not run: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    fields = Settings.model_fields
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=fields["local_llm_url"].default, help="this computer only")
    parser.add_argument("--model", default=fields["local_llm_model"].default, help="the id that /v1/models lists")
    parser.add_argument("--only", default="", help=f"some tests, with commas between: {', '.join(TESTS)}")
    parser.add_argument("--quick", action="store_true", help="leave out the 30-minute test")
    parser.add_argument("--minutes", type=float, default=30.0, help="length of the long test")
    parser.add_argument("--soak", type=int, default=0, metavar="MINUTES", help="only the graphics memory check (F29)")
    parser.add_argument("--meeting", action="store_true", help="only one meeting: first words and silences")
    parser.add_argument("--app", default="http://127.0.0.1:8000", help="where FounderOS runs (for --soak)")
    parser.add_argument("--slots", default="", help="how many requests at once Strata was started with (a note)")
    parser.add_argument("--strata-version", default="", help="for the report, for example 0.2.34")
    parser.add_argument("--out", type=Path, help="output folder (default: data/strata_measure/<time>)")
    args = parser.parse_args(argv)
    tests = tuple(t.strip() for t in args.only.split(",") if t.strip()) or TESTS
    unknown = [t for t in tests if t not in TESTS]
    if unknown:
        parser.error(f"unknown test(s): {', '.join(unknown)}; there are: {', '.join(TESTS)}")
    if args.minutes < 1:
        parser.error("--minutes must be at least 1")
    if args.soak < 0 or args.soak == 1:
        parser.error("--soak needs at least 2 minutes: the first one is the warm-up")
    if args.soak and args.meeting:
        parser.error("--soak and --meeting: one at a time")
    if args.quick:
        tests = tuple(t for t in tests if t != "soak")
    logger.remove()
    try:
        provider = LocalOpenAIProvider(args.url, args.model)
    except LocalAddressError as exc:
        parser.error(str(exc))
    out: Path = args.out or PROJECT_ROOT / "data" / "strata_measure" / datetime.now().strftime("%Y%m%d-%H%M%S")
    measure = Measure(provider, out, Plan(soak_minutes=args.minutes), say=lambda text: print(text, flush=True))
    about = {
        "Model": args.model, "Address": provider.base_url, "GPU": gpu_name(), "Strata": args.strata_version,
        "Slots": args.slots, "Date": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }  # fmt: skip
    print(f"Measuring {args.model} at {provider.base_url}. {about['GPU']}. Ctrl+C stops and writes the report.")
    code = 0
    try:
        if args.meeting:
            meeting(measure, args)
        else:
            asyncio.run(speech_soak(measure, args.app, args.soak) if args.soak else measure.run(tests))
    except KeyboardInterrupt:
        measure.stopped = True
    except LLMError as exc:
        print(f"Cannot measure: {exc}")
        print("Start Strata, wait until it has loaded the model, then run this again (--model for another model).")
        code = 2
    failed = (args.soak or args.meeting) and any(v.passed is False for v in measure.verdicts)
    if code == 0:
        print()
        print(measure.report(about))
        print(f"Report: {out / 'report.md'}")
        print(f"All numbers: {measure.csv}")
    return 1 if code == 0 and failed else code


if __name__ == "__main__":
    sys.exit(main())
