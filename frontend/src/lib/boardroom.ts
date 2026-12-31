/** M7b Boardroom: who is speaking, what each seat says under its face, and the live caption. Words only, no maths. */
import { teamOf, useWorkspace, type AgentView, type RunView, type Turn } from "@/lib/workspace";
import { cn } from "@/lib/utils";

export type SeatTone = "done" | "working" | "next" | "slow" | "switched" | "failed" | "idle";

const WORKING = new Set(["thinking", "querying_data", "searching_vault", "searching_web", "waiting_cloud", "verifying"]);

/** Under each face: done ✓ / thinking… / next / slow / switched to Qwen (founder F8d, F19). */
export function seatStatus(agent: Pick<AgentView, "status" | "slowReason" | "fallback">): { text: string; tone: SeatTone } {
  if (agent.fallback && agent.status !== "failed") {
    return agent.status === "done" ? { text: "done on Qwen ✓", tone: "switched" } : { text: "switched to Qwen", tone: "switched" };
  }
  if (agent.status === "done") return { text: "done ✓", tone: "done" };
  if (agent.status === "failed") return { text: "could not finish", tone: "failed" };
  if (agent.status === "cancelled") return { text: "held back", tone: "idle" };
  if (agent.slowReason) return { text: "slow", tone: "slow" };
  if (agent.status === "queued") return { text: "next", tone: "next" };
  if (WORKING.has(agent.status)) return { text: "thinking…", tone: "working" };
  return { text: agent.status, tone: "idle" };
}

/**
 * The one face that speaks. B4-fix4 F39 (31 Dec: Meera's seat stayed "speaking" while Priya and then George spoke): with
 * voice on, whoever's voice is playing now (`voice`: a seat, or null while nobody is heard), and never anyone else. With
 * voice off (undefined): the Advisor while the answer streams, else the agent that is working now (the last started).
 */
export function speakingId(run: RunView | null, agents: AgentView[], voice?: string | null): string | null {
  if (voice !== undefined) return voice;
  if (!run) return null;
  const working = agents.filter((a) => WORKING.has(a.status));
  if (working.length) {
    return [...working].sort((a, b) => (b.startedAt ?? "").localeCompare(a.startedAt ?? ""))[0]?.id ?? null;
  }
  if (run.status === "running" && run.answer) return "advisor";
  return null;
}

/** The live caption: what the voice is saying, else the last thing the Advisor said in the lane. */
export function caption(turns: Turn[], voiceSaying: string, heard: string): { who: "you" | "advisor"; text: string } | null {
  if (heard) return { who: "you", text: heard };
  if (voiceSaying) return { who: "advisor", text: voiceSaying };
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t = turns[i];
    if (t?.role === "lane" || t?.role === "slow" || t?.role === "amendment") {
      const text = t.role === "amendment" ? (t.offer ?? t.text) : t.text;
      if (text.trim()) return { who: "advisor", text };
    }
    if (t?.role === "you") return null; // the newest thing is the member's own question: nothing said since
  }
  return null;
}

/** "12 sources · 9 checks": what the options rest on, counted from the run (citations and Verifier checks). */
export function evidenceLine(run: RunView | null): string {
  if (!run) return "";
  const agents = run.result?.agents ?? [];
  const sources = new Set(agents.flatMap((a) => a.citations.map((c) => `${c.path}#${c.chunk_id ?? ""}`))).size;
  const checks = Object.values(run.agents).filter((a) => a.verified !== null).length;
  const parts = [];
  if (sources) parts.push(`${sources} ${sources === 1 ? "source" : "sources"}`);
  if (checks) parts.push(`${checks} ${checks === 1 ? "check" : "checks"}`);
  return parts.join(" · ");
}

/** The run the Boardroom shows: the newest run, or the open decision when a small question follows it. */
export function useBoardroomRun(): { run: RunView | null; decision: RunView | null } {
  const { currentRun, decisionRun, state } = useWorkspace();
  return { run: seatedRun(currentRun, decisionRun, Boolean(state.meetingClosed)), decision: decisionRun };
}

/**
 * MEETING_SPEC §11.3: in an open meeting everyone stays seated. A one-to-one answer (a run of one agent) never empties
 * the table: the meeting's team keeps its seats and the chosen agent speaks. Nobody leaves until the meeting closes.
 */
export function seatedRun(current: RunView | null, decision: RunView | null, closed: boolean): RunView | null {
  if (!current) return decision;
  const solo = current !== decision && Object.keys(current.agents).length <= 1 && (current.proposedTeam?.length ?? 0) <= 1;
  const team = decision !== null && Object.keys(decision.agents).length > 1;
  return !closed && solo && team ? decision : current;
}

/**
 * MEETING_SPEC §11.15 (F79): outside a meeting the boardroom shows the full roster: every advisor a team can draw on,
 * in seat order (§4: Librarian, Financial Analyst, Market Scout, then the others).
 */
export const FULL_ROSTER = [
  "librarian",
  "financial_analyst",
  "market_scout",
  "people_ops",
  "revenue_customer",
  "regulatory_tax",
  "prioritiser",
  "perspective_lens",
  "devils_advocate",
  "memo_writer",
];

/**
 * §11.15: who sits at the table. In a meeting, exactly the floor's roster (from the backend), whoever is speaking: a
 * one-to-one, a presentation or a hand-over never changes it. Agent cards from the runs only add each seat's status,
 * never a seat. B3-fix2 item 24 (15 Dec: after a restart #/boardroom showed the whole team seated): no record yet, or
 * the room at rest, is the Advisor alone: the team comes in when she brings it, or when a discussion is continued.
 */
export function rosterSeats(roster: string[] | null | undefined): string[] {
  return Array.isArray(roster) ? roster.filter((t) => t && t !== "advisor") : [];
}

/** The newest card of each agent type across the runs on the table (the decision first, the newest run over it). */
export function agentsByType(runs: (RunView | null)[]): Map<string, AgentView> {
  const byType = new Map<string, AgentView>();
  for (const run of runs) for (const a of teamOf(run)) byType.set(a.type, a);
  return byType;
}

/** Founder F25: the planner chooses 2 to 8 agents; the table never shows more seats than that. */
export const MAX_TEAM_SEATS = 8;

/**
 * Founder F25: one seat per agent the planner chose. A re-run (a second card of the same agent type) keeps one seat,
 * the newest; the order is the planner's.
 */
export function teamSeats<T extends { type: string }>(agents: T[]): T[] {
  const newest = new Map<string, T>();
  for (const a of agents) newest.set(a.type, a);
  const order: string[] = [];
  for (const a of agents) if (!order.includes(a.type)) order.push(a.type);
  return order.flatMap((t) => newest.get(t) ?? []).slice(0, MAX_TEAM_SEATS);
}

/**
 * Where each seat sits on the oval, in % of the table's box: the host at the top, the team evenly spaced around the
 * rest of the ellipse (never on the topic in the middle).
 */
export function seatPositions(n: number): { left: number; top: number }[] {
  const count = Math.max(1, n);
  return Array.from({ length: count }, (_, i) => {
    const angle = ((-90 + (i * 360) / count) * Math.PI) / 180;
    return { left: Math.round((50 + 45 * Math.cos(angle)) * 10) / 10, top: Math.round((50 + 41 * Math.sin(angle)) * 10) / 10 };
  });
}

/** A face's size for the number of seats: a step smaller for a big team, so 8 faces fit without overlapping. */
export function seatSize(n: number): number {
  return n <= 6 ? 60 : n <= 8 ? 52 : 46;
}

/** M7g-2b (F38): an option-card figure is never split inside the number. A long figure steps down a size; the cells
 * wrap to a new row, whole, when the card is too narrow for three. */
export function figureClass(text: string): string {
  const size = text.length > 13 ? "text-[11px]" : text.length > 10 ? "text-[12px]" : "text-[13px]";
  return cn("num whitespace-nowrap text-foreground", size);
}
