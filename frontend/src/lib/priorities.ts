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

/** M7g-2b (F41): bubbles that would sit on top of each other (every new, unscored entry starts in the middle) are
 * spread on a small ring around that spot, so each one can be seen, hovered and dragged. Display only: the scores,
 * and so the ranking, are untouched. Positions are 0..1 on both axes. */
export function spread(points: { name: string; x: number; y: number }[], radius = 0.09, near = 0.03): Record<string, { x: number; y: number }> {
  const out: Record<string, { x: number; y: number }> = {};
  const groups: { x: number; y: number; names: string[] }[] = [];
  for (const p of points) {
    const group = groups.find((g) => Math.abs(g.x - p.x) < near && Math.abs(g.y - p.y) < near);
    if (group) group.names.push(p.name);
    else groups.push({ x: p.x, y: p.y, names: [p.name] });
  }
  const clamp = (v: number) => Math.min(0.96, Math.max(0.04, v));
  for (const g of groups) {
    const [only] = g.names;
    if (g.names.length === 1 && only !== undefined) {
      out[only] = { x: g.x, y: g.y };
      continue;
    }
    const ring = radius * Math.min(2, 1 + (g.names.length - 2) / 6);
    g.names.forEach((name, i) => {
      const angle = (2 * Math.PI * i) / g.names.length - Math.PI / 2;
      out[name] = { x: clamp(g.x + ring * Math.cos(angle)), y: clamp(g.y + ring * Math.sin(angle)) };
    });
  }
  return out;
}
