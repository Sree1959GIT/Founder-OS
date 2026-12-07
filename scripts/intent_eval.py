"""MEETING_SPEC §12.9: how well the intent router understands real owner phrasings, on the real model.

    python scripts/intent_eval.py                  the local model (Ollama, FAST_LANE_MODEL or the main local model)
    python scripts/intent_eval.py --cloud          the cloud model from .env, when the privacy setting allows it
    python scripts/intent_eval.py --data FILE      another labelled set (same shape as tests/data/intent_phrasings.json)
    python scripts/intent_eval.py --cloud --pace 17   wait between calls (a free cloud tier's tokens-per-minute cap)

Runs every phrasing once (one understanding call each, as in the app) and prints the accuracy, per action, and each
miss. Put the total in HANDOVER.md; add every phrasing the founder reports as misread to the data file.
Exit code 0 always (it measures; it does not gate).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import Settings
from app.conversation.intent import IntentRouter
from app.conversation.intent_eval import DATA, evaluate, load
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


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cloud", action="store_true", help="use the cloud model (privacy setting permitting)")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--timeout", type=float, default=15.0, help="seconds per understanding call")
    parser.add_argument("--pace", type=float, default=0.0, help="seconds to wait between calls (rate limits)")
    args = parser.parse_args()
    settings = Settings()
    router = build_router(settings)
    if args.cloud and not (router.cloud_allowed and router.cloud is not None):
        print("No cloud model is configured or allowed in .env; use the local model (drop --cloud).")
        return 0
    provider: LLMProvider = _Cloud(router) if args.cloud else (build_fast_provider(settings) or router.local)
    rows = load(args.data)
    # F116: as in the app, a talk-to or repeat with no agent is filled from the words the owner used
    understanding = IntentRouter(lambda: provider, timeout_s=args.timeout, find=named_in)
    report = await evaluate(understanding, rows, pace_s=args.pace)
    print(f"Model: {getattr(provider, 'model', '') or provider.name}; phrasings: {len(rows)}")
    print("\n".join(report.lines()))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
