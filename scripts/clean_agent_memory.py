"""Clean the agents' memory of entries that were never decisions (B4b, decision 9).

    python scripts/clean_agent_memory.py              list the bad entries; nothing is changed
    python scripts/clean_agent_memory.py --apply      back up each file, then move the entries out of the vault
    python scripts/clean_agent_memory.py --workspace acme

An echo of the Advisor's own words ("Sorry, I didn't follow that.") could become a decision before B4b, and every agent
kept its findings under it. This lists those entries in `vault/<workspace>/agents/*/found.md`. With `--apply` each file
is first copied whole, then the entries move to `data/<workspace>/quarantine/agent-memory-<time>/`, where search does
not look. An entry whose finding is good, and whose thread is known, stays under that thread's decision. Your own notes
(`notes.md`) and everything else in the vault are never touched. Close FounderOS before `--apply`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import Settings  # noqa: E402
from app.conversation.threads import ThreadStore  # noqa: E402
from app.knowledge import brain_cleanup  # noqa: E402


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description="List, then move out, agent memory that was never a decision.")
    parser.add_argument("--apply", action="store_true", help="back up and move the listed entries (default: list only)")
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    settings = settings or Settings()
    workspace = args.workspace or settings.workspace_id
    vault, data = settings.workspace_vault_dir(workspace), settings.workspace_data_dir(workspace)
    found = brain_cleanup.bad_entries(vault, ThreadStore(data / "threads").all())
    print(f"Agent memory in {vault / 'agents'}")
    if not found:
        print("No bad entries. Nothing to do.")
        return 0
    for entry in found:
        print(f"\n[{entry.agent}] {entry.date} · {entry.question}\n  why: {entry.why}")
        print(f"  {'stays, under: ' + entry.decision if entry.decision else 'moves out'}")
    move = sum(not e.decision for e in found)
    print(f"\n{len(found)} bad entries: {move} to move out, {len(found) - move} to keep under their thread's decision.")
    if not args.apply:
        print("This was a list only: nothing was changed. To do it: python scripts/clean_agent_memory.py --apply")
        return 0
    done = brain_cleanup.apply(vault, data / "quarantine", found)
    print(f"Done: {done.moved} moved, {done.renamed} kept under their thread's decision.")
    print(f"The files as they were, and the entries: {done.folder}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
