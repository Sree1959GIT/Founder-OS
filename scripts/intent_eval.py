"""MEETING_SPEC §12.9: how well the intent router understands real owner phrasings, on the real model.

    python scripts/intent_eval.py                  the local model (Ollama, FAST_LANE_MODEL or the main local model)
    python scripts/intent_eval.py --provider strata   Strata on this PC, whatever .env says (--url, --model)
    python scripts/intent_eval.py --cloud          the cloud model from .env, when the privacy setting allows it
    python scripts/intent_eval.py --data FILE      another labelled set (same shape as tests/data/intent_phrasings.json)
    python scripts/intent_eval.py --cloud --pace 17   wait between calls (a free cloud tier's tokens-per-minute cap)
    python scripts/intent_eval.py --fake-qwen      no model: a fake that makes the local qwen's known mistakes (CI)

Runs every phrasing once (one understanding call each, as in the app) and prints the accuracy, per action, and each
miss. Put the total in HANDOVER.md; add every phrasing the founder reports as misread to the data file.
Exit code 0 (it measures; it does not gate), except --fake-qwen, which fails unless every phrasing is right.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.conversation.intent import IntentRouter
from app.conversation.intent_eval import DATA, evaluate, fake_qwen, load
from app.conversation.manager import named_in
from app.llm.base import LLMProvider
from app.llm.router import build_fast_provider, build_router


class _Cloud(LLMProvider):
    name = "cloud-through-router"
    supports_tools = False

    def __init__(self, router: object) -> None:
        self.router = router

    async def _complete(self, messages, tools, json_schema):  # type: ignore[no-untyped-def]
        return await self.router.complete("cloud", messages, json_schema=json_schema, agent_type="advisor")  # type: ignore[attr-defined]


def local_settings(provider: str | None, url: str | None = None, model: str | None = None) -> Settings:
    """.env's settings, with the local model chosen on the command line."""
    chosen: dict[str, object] = {}
    if provider == "strata":
        chosen = {"llm_provider": "strata", "local_llm_url": url, "local_llm_model": model}
    elif provider == "ollama":
        chosen = {"llm_provider": "ollama", "ollama_chat_model": model, "fast_lane_model": model}
    return Settings(**{k: v for k, v in chosen.items() if v})  # type: ignore[arg-type]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cloud", action="store_true", help="use the cloud model (privacy setting permitting)")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--timeout", type=float, default=15.0, help="seconds per understanding call")
    parser.add_argument("--fake-qwen", action="store_true", help="the fake local model (no Ollama, no network)")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds to wait between calls (rate limits)")
    parser.add_argument("--provider", choices=["ollama", "strata"], help="the local model's server (default: .env)")
    parser.add_argument("--url", help="with --provider strata: its address on this computer")
    parser.add_argument("--model", help="with --provider: the model's id")
    args = parser.parse_args()
    rows = load(args.data)
    if args.fake_qwen:
        fake = fake_qwen(rows)
        raw = await evaluate(IntentRouter(lambda: fake, timeout_s=args.timeout), rows)
        print(f"Model: fake qwen (the local model's known mistakes); phrasings: {len(rows)}")
        print("Without the mends (the model's own answers, as the floor takes them):")
        print("\n".join(raw.lines()))
        report = await evaluate(IntentRouter(lambda: fake, timeout_s=args.timeout, find=named_in), rows)
        print("With the mends (the app):")
        print("\n".join(report.lines()))
        return 0 if report.correct == report.total else 1
    settings = local_settings(args.provider, args.url, args.model)
    router = build_router(settings)
    if args.cloud and not (router.cloud_allowed and router.cloud is not None):
        print("No cloud model is configured or allowed in .env; use the local model (drop --cloud).")
        return 0
    provider: LLMProvider = _Cloud(router) if args.cloud else (build_fast_provider(settings) or router.local)
    # F116: as in the app, a talk-to or repeat with no agent is filled from the words the owner used
    understanding = IntentRouter(lambda: provider, timeout_s=args.timeout, find=named_in)
    report = await evaluate(understanding, rows, pace_s=args.pace)
    print(f"Model: {getattr(provider, 'model', '') or provider.name}; phrasings: {len(rows)}")
    print("\n".join(report.lines()))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
