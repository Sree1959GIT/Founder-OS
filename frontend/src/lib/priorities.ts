/** Founder F32: the Prioritisation Matrix's plain-words help. Words only: the ranking is computed by the backend. */
import type { OptionScore } from "@/lib/api";

/** Founder F32: each quadrant says what it means, in plain words, on hover or focus. */
export const QUADRANTS = [
  { name: "Plan carefully", area: "left-0 top-0", label: "left-3 top-2 text-signal-soft", help: "Plan carefully: high value but hard to do. Break it into steps first." },
  { name: "Do now", area: "right-0 top-0", label: "right-3 top-2 text-ok", help: "Do now: high value and easy to do. Start these first." },
  { name: "Drop", area: "bottom-0 left-0", label: "bottom-2 left-3 text-muted-foreground", help: "Drop: low value and hard to do. Set these aside unless something changes." },
  { name: "Quick wins", area: "bottom-0 right-0", label: "bottom-2 right-3 text-info", help: "Quick wins: easy to do, smaller value. Fit them in when you can." },
];

/** Founder F32: what a move changed, in one line: "Moved from Plan carefully to Do now; rank 2 → 1". */
export function movedLine(name: string, before: OptionScore | undefined, after: OptionScore | undefined): string {
  if (!before || !after) return "";
  const where =
    before.quadrant && after.quadrant && before.quadrant !== after.quadrant
      ? `Moved from ${before.quadrant} to ${after.quadrant}`
      : `Still in ${after.quadrant ?? "the middle"}`;
  const rank = before.rank !== after.rank ? `rank ${before.rank} → ${after.rank}` : `rank stays ${after.rank}`;
  return `${name}: ${where}; ${rank}.`;
}
