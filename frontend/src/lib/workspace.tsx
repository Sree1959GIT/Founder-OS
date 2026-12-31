/* eslint-disable react-refresh/only-export-components -- the hook and its provider belong together */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  type Dispatch,
  type ReactNode,
} from "react";

import {
  answerAmendment,
  answerQueue,
  continueOnLocal,
  fetchRun,
  keepWaiting,
  postOpenThread,
  postTurn,
  setQuiet,
  streamRun,
  type AgentEvent,
  type AgentInstance,
  type Artifact,
  type ChatResult,
  type DecisionFrame,
  type OpenMeeting,
  type TurnOutcome,
} from "@/lib/api";
import { load, save, unfinished } from "@/lib/persist";
import { isDecisionQuestion, runTitle } from "@/lib/format";

export interface AgentView extends AgentInstance {
  status: string;
  step: string;
  startedAt: string | null;
  endedAt: string | null;
  elapsedMs: number | null;
  verified: boolean | null;
  tokens: number | null;
  costUsd: number | null;
  provided: string;
  artifactIds: string[];
  checks: number;
  /** Founder F8d: the slow-agent offer on the agent's own card ("" when none). */
  slowReason?: string;
  /** Founder F19: "Groq hit its per-minute limit, so People & Ops finished on Qwen on our server." ("" when not). */
  fallback?: string;
}

export interface RunView {
  id: string;
  message: string;
  startedAt: string;
  status: "running" | "done" | "rejected" | "failed" | "cancelled";
  intent: string | null;
  decisionType: string | null;
  reversibility: string | null;
  needsApproval: boolean;
  awaitingApproval: boolean;
  /** M7g-2a (brief item 2): the founder agrees this team ("Anyone else, or fewer?") before it starts. */
  agree?: boolean;
  proposedTeam: AgentInstance[];
  questions: string[];
  frame: DecisionFrame | null;
  agents: Record<string, AgentView>;
  order: string[];
  artifacts: Artifact[];
  answer: string;
  result: ChatResult | null;
  verified: boolean | null;
  lastSeq: number;
  /** Founder RL2: where the run is ("Step 2 of 3: Market Scout working…", "Verifying…", "Done"). */
  progress: string;
}

export type Turn =
  | { id: string; role: "you"; text: string }
  | { id: string; role: "advisor"; runId: string }
  | {
      id: string;
      role: "lane";
      text: string;
      kind: "narration" | "recap" | "reply";
      lineKey?: string;
      /** B3-fix item 2: who said it aloud ("Priya"), for a line the voice said; the Advisor's own lines have none. */
      who?: string;
      /** B4-fix1 F12: the line as the app wrote it, when she said it in other words (`text`): one line, not two. */
      gist?: string;
      /** It has been said aloud. */
      heard?: boolean;
    }
  | {
      id: string;
      role: "amendment";
      amendmentId: string;
      text: string;
      status: "offered" | "accepted" | "declined";
      /** The offer in the lane's own words, the ones the voice says. */
      offer?: string;
      /** The run the change would restart. */
      runId?: string;
    }
  | { id: string; role: "queued"; queueId: string; text: string; status: "queued" | "offered" | "accepted" | "declined" }
  | {
      /** Founder F8: a cloud agent well past its usual time. Qwen only with the member's OK. */
      id: string;
      role: "slow";
      runId: string;
      agentId: string;
      text: string;
      reason: string;
      status: "offered" | "local" | "waiting";
    };

/** The agents of a run, in the order they were spawned. */
/**
 * Founder F28: the open decision is the newest run of a real decision question, or a run that carries the same
 * decision's frame (a change, a re-run of one agent, Accept writing its memo). Small talk never opens one.
 */
/** The question that opened the current decision (its re-runs and memo runs carry other words). */
export function decisionQuestion(runs: RunView[]): string | null {
  return (
    runs
      .filter((r) => (r.frame || r.decisionType) && isDecisionQuestion(r.message))
      .sort((a, b) => b.startedAt.localeCompare(a.startedAt))[0]?.message ?? null
  );
}

export function openDecision(runs: RunView[], dropped: string[] = []): RunView | null {
  // §11.46: a dropped decision, and every run on the same decision, is no longer offered.
  const gone = runs.filter((r) => dropped.includes(r.id));
  const sameAsGone = (r: RunView) =>
    gone.some((g) => g.id === r.id || (g.frame && r.frame && g.frame.type === r.frame.type && g.frame.subject === r.frame.subject) || g.message === r.message);
  runs = runs.filter((r) => !sameAsGone(r));
  const asked = runs.filter((r) => (r.frame || r.decisionType) && isDecisionQuestion(r.message));
  const same = (r: RunView) =>
    Boolean(r.frame) && asked.some((d) => d.frame && d.frame.type === r.frame?.type && d.frame.subject === r.frame?.subject);
  return (
    runs
      .filter((r) => asked.includes(r) || same(r))
      .sort((a, b) => b.startedAt.localeCompare(a.startedAt))[0] ?? null
  );
}

/**
 * B4-fix3 F32 (31 Dec: the charter said "part-time CFO", the table and its options were Dubai's): with a meeting open, the
 * decision on screen is that meeting's (its run, or a later run on the same decision), never the newest of another one.
 */
export function meetingDecision(runs: RunView[], meeting: OpenMeeting): RunView | null {
  const own = runs.find((r) => r.id === meeting.run_id) ?? null;
  const asked = (r: RunView) => r.message.replace(/(?:\n| · changed: )[\s\S]*$/, "").trim();
  const same = (r: RunView) =>
    r.id === meeting.run_id ||
    (Boolean(r.frame || r.decisionType) &&
      (asked(r) === meeting.question || Boolean(own?.frame && r.frame && own.frame.type === r.frame.type && own.frame.subject === r.frame.subject)));
  return runs.filter(same).sort((a, b) => b.startedAt.localeCompare(a.startedAt))[0] ?? null;
}

export const teamOf = (run: RunView | null): AgentView[] =>
  run ? run.order.flatMap((id) => run.agents[id] ?? []) : [];

export interface WorkspaceState {
  sessionId: string | null;
  quiet: boolean;
  turns: Turn[];
  runs: Record<string, RunView>;
  currentRunId: string | null;
  /** B4-fix3 F32: the meeting that is open: its run is the decision on screen, never the newest other one. */
  openMeeting?: OpenMeeting | null;
  sending: boolean;
  error: string | null;
  /** Events that arrived before this window knew their run or session: the POST returns after the run has started. */
  held: AgentEvent[];
  /** M7g-2a (brief item 3): the one agent the founder is talking to; null: the Advisor and the whole team. */
  talkingTo?: string | null;
  /** M7g-2b (F50): the meeting was closed: the agents have left the table (the decision stays open). */
  meetingClosed?: boolean;
  /**
   * MEETING_SPEC §11.15 (F79): the meeting's roster (agent types) seated at the table, from the backend's floor; null
   * outside a meeting (the boardroom shows the full roster). Never derived from the run that is speaking.
   */
  seats?: string[] | null;
  /** F179 (fix round 11): the decision a one-to-one carries, from the backend: the table's topic when no decision run
   * is open on screen (never "Your next decision" right after the meeting on it). */
  topic?: string | null;
  /** MEETING_SPEC §11.46: decision runs the owner dropped: kept, never offered again. */
  dropped?: string[];
  /**
   * F146 (9 Dec, §11.39): a call moved to the next model in the list. Shown, not spoken: a small badge by the
   * Advisor's face for about 4 s ("Switching to Gemini · gemini-3.8-flash"). `at` is when it arrived (ms).
   */
  switching?: { text: string; at: number } | null;
}

type Action =
  | { type: "session"; id: string }
  | { type: "quiet"; quiet: boolean }
  | { type: "sending"; sending: boolean }
  | { type: "error"; error: string | null }
  | { type: "turn"; turn: Turn }
  | { type: "said"; text: string; who?: string; shown?: string }
  | { type: "run"; runId: string; message: string }
  | { type: "event"; event: AgentEvent }
  | { type: "delta"; runId: string; text: string }
  | { type: "result"; runId: string; result: ChatResult }
  | { type: "run-ended"; runId: string; status: RunView["status"] }
  | { type: "amendment"; id: string; status: "accepted" | "declined" }
  | { type: "card-last"; id: string }
  | { type: "uncard"; runIds: string[] }
  | { type: "drop"; runId: string }
  | { type: "queue"; id: string; status: "accepted" | "declined" }
  | { type: "slow"; id: string; status: "local" | "waiting" }
  | { type: "talking"; agent: string | null }
  | { type: "meeting"; closed: boolean }
  | { type: "seats"; seats: string[] | null }
  | { type: "topic"; topic: string }
  | { type: "open-meeting"; meeting: OpenMeeting | null };

export const initialState: WorkspaceState = {
  sessionId: null,
  quiet: false,
  turns: [],
  runs: {},
  currentRunId: null,
  sending: false,
  error: null,
  held: [],
};

const MAX_HELD = 2000;
const RECOVER_WAIT_MS = 3000;
const RECOVER_ATTEMPTS = 400; // 20 minutes: longer than any run

export const LANE_EVENTS = new Set(["narration", "recap", "amendment.offered", "queue.added", "queue.offered", "slow.offered", "spend"]);

function emptyRun(id: string, message: string, at: string): RunView {
  return {
    id,
    message,
    startedAt: at,
    status: "running",
    intent: null,
    decisionType: null,
    reversibility: null,
    needsApproval: false,
    awaitingApproval: false,
    proposedTeam: [],
    questions: [],
    frame: null,
    agents: {},
    order: [],
    artifacts: [],
    answer: "",
    result: null,
    verified: null,
    lastSeq: 0,
    progress: "",
  };
}

function agentFrom(instance: AgentInstance, at: string): AgentView {
  return {
    ...instance,
    status: "queued",
    step: "",
    startedAt: at,
    endedAt: null,
    elapsedMs: null,
    verified: null,
    tokens: null,
    costUsd: null,
    provided: instance.provider,
    artifactIds: [],
    checks: 0,
    slowReason: "",
    fallback: "",
  };
}

function withRunEvent(run: RunView, event: AgentEvent): RunView {
  if (event.seq && event.seq <= run.lastSeq) return run;
  const next: RunView = { ...run, lastSeq: event.seq || run.lastSeq };
  const data = event.data;
  const agentId = event.agent_id ?? "";
  const agent = next.agents[agentId];
  switch (event.type) {
    case "run.started":
      next.message = (data.message as string) || next.message;
      next.startedAt = event.at;
      break;
    case "team.proposed":
      next.intent = (data.intent as string) ?? null;
      next.decisionType = (data.decision_type as string) ?? null;
      next.reversibility = (data.reversibility as string) ?? null;
      next.proposedTeam = (data.team as AgentInstance[]) ?? [];
      next.needsApproval = Boolean(data.needs_approval);
      next.awaitingApproval = Boolean(data.needs_approval);
      next.agree = Boolean(data.agree);
      next.questions = (data.questions as string[]) ?? [];
      next.frame = (data.decision_frame as DecisionFrame | null) ?? null;
      break;
    case "team.approved":
    case "team.rejected":
      next.awaitingApproval = false;
      break;
    case "agent.spawned": {
      const instance = data as unknown as AgentInstance;
      next.agents = { ...next.agents, [instance.id]: agentFrom(instance, event.at) };
      next.order = next.order.includes(instance.id) ? next.order : [...next.order, instance.id];
      break;
    }
    case "agent.status":
      if (agent) {
        const status = data.status as string;
        const ended = status === "cancelled" || status === "failed";
        next.agents = {
          ...next.agents,
          [agentId]: {
            ...agent,
            status,
            startedAt: status === "queued" ? agent.startedAt : (agent.startedAt ?? event.at),
            endedAt: ended ? event.at : agent.endedAt,
          },
        };
      }
      break;
    case "agent.step":
      if (agent) next.agents = { ...next.agents, [agentId]: { ...agent, step: data.step as string } };
      break;
    case "agent.rerun":
      if (agent) {
        next.agents = {
          ...next.agents,
          [agentId]: { ...agent, brief: data.brief as string, status: "queued", endedAt: null, elapsedMs: null },
        };
      }
      break;
    case "agent.artifact": {
      const artifact = data.artifact as Artifact;
      next.artifacts = [...next.artifacts.filter((a) => a.id !== artifact.id), artifact];
      if (agent) {
        next.agents = { ...next.agents, [agentId]: { ...agent, artifactIds: [...agent.artifactIds, artifact.id] } };
      }
      break;
    }
    case "agent.done":
      if (agent) {
        const tokens = data.tokens as { input_tokens?: number; output_tokens?: number } | undefined;
        next.agents = {
          ...next.agents,
          [agentId]: {
            ...agent,
            status: (data.status as string) ?? "done",
            endedAt: event.at,
            elapsedMs: (data.elapsed_ms as number) ?? null,
            verified: (data.verified as boolean | null) ?? null,
            provided: (data.provider as string) || agent.provider,
            tokens: tokens ? (tokens.input_tokens ?? 0) + (tokens.output_tokens ?? 0) : null,
            costUsd: (data.est_cost_usd as number | null) ?? null,
            checks: ((data.issues as unknown[]) ?? []).length,
          },
        };
      }
      break;
    case "agent.slow":
      if (agent) next.agents = { ...next.agents, [agentId]: { ...agent, slowReason: (data.reason as string) || "slow" } };
      break;
    case "agent.fallback":
      if (agent) next.agents = { ...next.agents, [agentId]: { ...agent, fallback: (data.text as string) || "", slowReason: "" } };
      break;
    case "run.progress":
      next.progress = (data.text as string) ?? next.progress;
      break;
    case "run.finished": {
      const status = data.status as RunView["status"];
      next.status = status === "done" || status === "rejected" || status === "cancelled" ? status : "failed";
      next.verified = (data.verified as boolean | undefined) ?? next.verified;
      next.awaitingApproval = false;
      break;
    }
    default:
      break;
  }
  return next;
}

/** §11.15: the seats a backend message carries; undefined when it says nothing about them (an older backend). */
export function seatsIn(data: Record<string, unknown>): string[] | null | undefined {
  // B1b (item 5): the seats are only ever the situation record's list. A message with no list ("seats": null) changes
  // nothing on the table; it never means "every agent" (that drew all 11 faces for a moment mid-hand-over).
  if (!("seats" in data)) return undefined;
  const seats = data.seats;
  return Array.isArray(seats) ? seats.map(String) : undefined;
}

/**
 * F118 (founder test 7 Dec): a run that belongs to a meeting (the agreed team moving to the boardroom, or any run while
 * the table is seated) is presented at the table by its agents, so with the voice on it gets no "Advisor answer" card.
 */
export function inMeeting(data: Record<string, unknown>): boolean {
  const seats = seatsIn(data);
  return data.go_to === "boardroom" || (Array.isArray(seats) && seats.length > 0);
}

/**
 * B4-fix1 F14: what a run id this screen has not seen means. Only a run this turn started gets a card. A reply also
 * carries the id of the run last talked about; after a reload that is an old thread's, and its card ("Proposed:
 * Travel-led pilot … waiting for your approval") was shown under a new topic. An old run is followed, with no card,
 * only when its meeting is open.
 */
export function newRun(outcome: Record<string, unknown>, known: boolean, boardroom = false): "card" | "follow" | "none" {
  if (!outcome.run_id || known) return "none";
  if (outcome.started_run === true) return "card";
  return inMeeting(outcome) || boardroom ? "follow" : "none";
}

/**
 * F118: whether a newly started run gets an "Advisor answer" card in the conversation. With the voice on, a meeting run
 * is presented at the table by its agents, so it gets none; typed (voice off), the card is where its answer is read.
 */
export function answerCard(
  outcome: Record<string, unknown>,
  voiced: boolean,
  seated: string[] | null | undefined = null,
  boardroom = false,
): boolean {
  // F118 again (7 Dec, live): an outcome may carry no seats (a restarted meeting, a turn mid-agenda), so the table
  // already seated, or the boardroom page itself, also makes it a meeting run.
  const atTable = inMeeting(outcome) || (Array.isArray(seated) && seated.length > 0) || boardroom;
  return !(voiced && atTable);
}

function sameSeats(a: string[] | null | undefined, b: string[] | null): boolean {
  if (!a || !b) return (a ?? null) === b;
  return a.length === b.length && a.every((x, i) => x === b[i]);
}

function laneTurn(original: WorkspaceState, event: AgentEvent): WorkspaceState {
  const data = event.data;
  const id = `lane-${event.seq}`;
  if (original.turns.some((t) => t.id === id)) return original;
  const sessionId = data.session_id as string | undefined;
  if (original.sessionId && sessionId && sessionId !== original.sessionId) return original;
  if (!original.sessionId) return original; // another window's conversation
  // §11.15: every lane event says who is seated (the floor's roster).
  const seats = seatsIn(data);
  const state = seats === undefined || sameSeats(original.seats, seats) ? original : { ...original, seats };
  // MEETING_SPEC §11.38 (F113): status chatter ("Team: …", "… is waiting for a cloud model.", "The answer is ready…",
  // the cost after each answer) belongs in the Agents window only, never in the conversation.
  if (data.kind === "switching" && typeof data.text === "string") {
    // F146: never a conversation line; the boardroom shows it as a badge by the Advisor's face.
    return { ...state, switching: { text: data.text, at: Date.now() } };
  }
  if (data.chatter === true) return state;
  if (event.type === "spend") {
    // Founder F12: what the decision cost, in the member's currency, as one lane line.
    const turn: Turn = { id, role: "lane", text: data.text as string, kind: "recap" };
    return { ...state, turns: [...state.turns, turn] };
  }
  if (event.type === "slow.offered") {
    const agentId = (data.agent as string | undefined) ?? event.agent_id ?? "";
    if (state.turns.some((t) => t.role === "slow" && t.agentId === agentId && t.runId === data.run)) return state;
    const turn: Turn = {
      id,
      role: "slow",
      runId: (data.run as string | undefined) ?? event.run_id,
      agentId,
      text: data.text as string,
      reason: (data.reason as string | undefined) ?? "",
      status: "offered",
    };
    return { ...state, turns: [...state.turns, turn] };
  }
  if (event.type === "narration" || event.type === "recap") {
    // Founder F17: a line with a key ("People & Ops is waiting for a cloud model.") is one line per agent, updated in
    // place, never added again.
    const lineKey = (data.line_key as string | undefined) || undefined;
    const same = lineKey ? state.turns.findIndex((t) => t.role === "lane" && t.lineKey === lineKey) : -1;
    if (same >= 0) {
      const turns = [...state.turns];
      turns[same] = { ...(turns[same] as Extract<Turn, { role: "lane" }>), text: data.text as string };
      return { ...state, turns };
    }
    // B4-fix1 F12: she may have said it, in her words, before its event got here
    if (event.type === "narration" && saidSinceOwner(state.turns, data.text as string, true) >= 0) return state;
    const turn: Turn = { id, role: "lane", text: data.text as string, kind: event.type, lineKey };
    return { ...state, turns: [...state.turns, turn] };
  }
  if (event.type === "amendment.offered") {
    // One change, one card (M5 re-test T3), however often its offer arrives.
    if (state.turns.some((t) => t.role === "amendment" && t.amendmentId === data.amendment_id)) return state;
    const turn: Turn = {
      id,
      role: "amendment",
      amendmentId: data.amendment_id as string,
      text: data.text as string,
      status: "offered",
      offer: (data.reply as string | undefined) || undefined,
      runId: event.run_id,
    };
    return { ...state, turns: [...state.turns, turn] };
  }
  const queueId = data.queue_id as string;
  if (event.type === "queue.added") {
    const turn: Turn = { id, role: "queued", queueId, text: data.text as string, status: "queued" };
    return { ...state, turns: [...state.turns, turn] };
  }
  if (event.type === "queue.offered") {
    const known = state.turns.some((t) => t.role === "queued" && t.queueId === queueId);
    if (!known) {
      const turn: Turn = { id, role: "queued", queueId, text: data.text as string, status: "offered" };
      return { ...state, turns: [...state.turns, turn] };
    }
    // The offer comes after the answer, so it moves below it: an offer scrolled out of sight is one never seen.
    const offered: Turn[] = state.turns.flatMap((t) =>
      t.role === "queued" && t.queueId === queueId ? [{ ...t, status: "offered" as const }] : [],
    );
    return {
      ...state,
      turns: [...state.turns.filter((t) => !(t.role === "queued" && t.queueId === queueId)), ...offered],
    };
  }
  return state;
}

/** The answer reads after the team's narration, so its card moves down when its first words arrive. */
function advisorLast(turns: Turn[], runId: string): Turn[] {
  const id = `advisor-${runId}`;
  const card = turns.find((t) => t.id === id);
  return card ? [...turns.filter((t) => t.id !== id), card] : turns;
}

/**
 * A change still on offer when the answer arrives stays the open question (M5 re-test T3: one change, one card):
 * its card moves below the answer, where it is seen, instead of a second offer being written there.
 */
function openChangeLast(turns: Turn[], runId: string): Turn[] {
  const open = turns.filter((t) => t.role === "amendment" && t.status === "offered" && t.runId === runId);
  return open.length ? [...turns.filter((t) => !open.includes(t)), ...open] : turns;
}

/** On Home (#/ or no hash): the only place a team is agreed before the boardroom opens (M7g-2a). */
export const onHome = () => ["", "#", "#/"].includes(window.location.hash);

/** B3-fix item 2: the index of a lane line with these words since the owner's last turn, or -1. B4-fix1 F12: also when
 * she said it in other words (`gist`). `heard`: only a line that has been said aloud. */
export function saidSinceOwner(turns: Turn[], text: string, heard = false): number {
  const clean = text.trim();
  for (let i = turns.length - 1; i >= 0; i--) {
    const t = turns[i];
    if (!t || t.role === "you") return -1;
    if (t.role === "lane" && (t.text.trim() === clean || t.gist === clean) && (t.heard || !heard)) return i;
  }
  return -1;
}

/** B4-fix1 F12: a line written on the screen before the owner's last turn and said only now, or -1. */
function unheard(turns: Turn[], text: string): number {
  for (let i = turns.length - 1; i >= Math.max(0, turns.length - 12); i--) {
    const t = turns[i];
    if (t?.role === "lane" && t.kind !== "recap" && !t.heard && t.text.trim() === text) return i;
  }
  return -1;
}

export function reducer(state: WorkspaceState, action: Action): WorkspaceState {
  switch (action.type) {
    case "talking":
      return { ...state, talkingTo: action.agent };
    case "meeting":
      return { ...state, meetingClosed: action.closed };
    case "seats":
      return sameSeats(state.seats, action.seats) ? state : { ...state, seats: action.seats };
    case "open-meeting":
      return state.openMeeting?.run_id === action.meeting?.run_id && state.openMeeting?.topic === action.meeting?.topic
        ? state
        : { ...state, openMeeting: action.meeting };
    case "topic":
      return state.topic === action.topic ? state : { ...state, topic: action.topic };
    case "session": {
      let next: WorkspaceState = { ...state, sessionId: action.id };
      for (const event of state.held) {
        if (LANE_EVENTS.has(event.type)) next = laneTurn(next, event);
      }
      return next;
    }
    case "quiet":
      return { ...state, quiet: action.quiet };
    case "sending":
      return { ...state, sending: action.sending };
    case "error":
      return { ...state, error: action.error };
    case "turn": {
      const turn = action.turn;
      // B3-fix item 2: a reply the voice has already put in the transcript as it was heard is not shown twice
      if (turn.role === "lane" && turn.kind === "reply" && saidSinceOwner(state.turns, turn.text) >= 0) return state;
      return { ...state, turns: [...state.turns, turn] };
    }
    case "said": {
      // B3-fix item 2: every line said aloud is in the transcript, with who said it (an agent's answer in a meeting
      // was only spoken: five founder turns in a row on screen)
      const text = action.text.trim();
      if (!text) return state;
      // B4-fix1 F12: the words said take the place of the line as the app wrote it ("Want a deeper look?" was on
      // screen, and "If you want to dig deeper…" came under it)
      const gist = action.shown?.trim() || undefined;
      const said = { text, heard: true, ...(gist && gist !== text ? { gist } : {}) };
      const exact = saidSinceOwner(state.turns, text);
      const at = exact >= 0 || !gist ? exact : saidSinceOwner(state.turns, gist);
      const same = state.turns[at];
      if (same?.role === "lane") {
        const turns = [...state.turns];
        turns[at] = { ...same, ...said, who: same.who ?? action.who };
        return { ...state, turns };
      }
      const late = unheard(state.turns, gist ?? text);
      const old = state.turns[late];
      if (old?.role === "lane") {
        const moved: Turn = { ...old, ...said, who: old.who ?? action.who };
        return { ...state, turns: [...state.turns.filter((_, i) => i !== late), moved] };
      }
      const id = `said-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      return { ...state, turns: [...state.turns, { id, role: "lane", kind: "reply", who: action.who, ...said }] };
    }
    case "run": {
      const existing = state.runs[action.runId];
      let run = existing ?? emptyRun(action.runId, action.message, new Date().toISOString());
      for (const event of state.held) {
        if (event.run_id === action.runId) run = withRunEvent(run, event);
      }
      return {
        ...state,
        currentRunId: action.runId,
        runs: { ...state.runs, [action.runId]: run },
        held: state.held.filter((e) => e.run_id !== action.runId),
      };
    }
    case "event": {
      const { event } = action;
      let next = state;
      if (LANE_EVENTS.has(event.type)) next = laneTurn(next, event);
      const known = next.runs[event.run_id];
      if (!known) {
        // Only this window's runs fill the canvas: replayed history from earlier sessions just ages out of here.
        return { ...next, held: [...next.held, event].slice(-MAX_HELD) };
      }
      return { ...next, runs: { ...next.runs, [event.run_id]: withRunEvent(known, event) } };
    }
    case "delta": {
      const run = state.runs[action.runId];
      if (!run) return state;
      return {
        ...state,
        turns: run.answer ? state.turns : advisorLast(state.turns, action.runId),
        runs: { ...state.runs, [action.runId]: { ...run, answer: run.answer + action.text } },
      };
    }
    case "result": {
      const run = state.runs[action.runId] ?? emptyRun(action.runId, action.result.message, new Date().toISOString());
      const { result } = action;
      const status: RunView["status"] = result.status === "rejected" ? "rejected" : "done";
      // B3-fix item 13: a meeting continued after a restart was followed under the words that continued it
      // ("Continue a discussion."); its result names the decision it is about, the table's title and options
      const message = !isDecisionQuestion(run.message) && isDecisionQuestion(result.message) ? result.message : run.message;
      const updated: RunView = {
        ...run,
        message,
        answer: result.answer,
        result,
        status,
        verified: result.verified,
        frame: result.decision_frame ?? run.frame,
        reversibility: result.reversibility ?? run.reversibility,
        decisionType: result.decision_type ?? run.decisionType,
        intent: result.intent,
        awaitingApproval: false,
        artifacts: result.artifacts.length ? result.artifacts : run.artifacts,
      };
      return {
        ...state,
        turns: openChangeLast(run.answer ? state.turns : advisorLast(state.turns, action.runId), action.runId),
        runs: { ...state.runs, [action.runId]: updated },
      };
    }
    case "run-ended": {
      const run = state.runs[action.runId];
      if (!run || run.status !== "running") return state;
      return { ...state, runs: { ...state.runs, [action.runId]: { ...run, status: action.status } } };
    }
    case "drop":
      return (state.dropped ?? []).includes(action.runId) ? state : { ...state, dropped: [...(state.dropped ?? []), action.runId] };
    case "uncard": {
      // F118 (third time): a run started on Home that turns out to be the meeting's (its team agreed, the table seated)
      // is presented at the table: its "Advisor answer" card leaves the conversation, before or after its answer.
      const gone = state.turns.filter((t) => t.role === "advisor" && action.runIds.includes(t.runId));
      return gone.length ? { ...state, turns: state.turns.filter((t) => !gone.includes(t)) } : state;
    }
    case "card-last": {
      const card = state.turns.filter((t) => t.role === "amendment" && t.amendmentId === action.id && t.status === "offered");
      return card.length ? { ...state, turns: [...state.turns.filter((t) => !card.includes(t)), ...card] } : state;
    }
    case "amendment":
      return {
        ...state,
        turns: state.turns.map((t) =>
          t.role === "amendment" && t.amendmentId === action.id ? { ...t, status: action.status } : t,
        ),
      };
    case "slow":
      return {
        ...state,
        turns: state.turns.map((t) => (t.role === "slow" && t.id === action.id ? { ...t, status: action.status } : t)),
      };
    case "queue":
      return {
        ...state,
        turns: state.turns.map((t) =>
          t.role === "queued" && t.queueId === action.id ? { ...t, status: action.status } : t,
        ),
      };
  }
}

interface WorkspaceApi {
  state: WorkspaceState;
  dispatch: Dispatch<Action>;
  send: (text: string) => Promise<void>;
  /** B3-fix5 C2: Home's thread card opens the thread by its id (voice off). */
  openThread: (id: string, title: string) => Promise<void>;
  follow: (runId: string, message: string) => void;
  toggleQuiet: () => Promise<void>;
  amendment: (id: string, accept: boolean) => Promise<void>;
  queued: (id: string, accept: boolean) => Promise<void>;
  /** Founder F8: the member's answer to "continue on Qwen, or keep waiting?". */
  slow: (id: string, local: boolean) => Promise<void>;
  /** A turn the founder spoke: the voice socket already sent it to the lane, so only its outcome is shown. */
  spoken: (text: string, outcome: TurnOutcome) => void;
  currentRun: RunView | null;
  /** The latest decision stays open on the canvas when a small question follows it. */
  decisionRun: RunView | null;
  /** Founder F22: the turns restored from an earlier visit, by id (shown folded, never recited). */
  restoredTurnIds: ReadonlySet<string>;
}

const Context = createContext<WorkspaceApi | null>(null);

/**
 * Every event type the page listens for on /api/events. An SSE frame with a named event reaches only a listener for
 * that name, so a type missing here is dropped in the browser (founder F8d: the slow offer was sent, never shown).
 */
export const EVENT_TYPES = [
  "run.started",
  "team.proposed",
  "team.approved",
  "team.rejected",
  "agent.spawned",
  "agent.status",
  "agent.step",
  "agent.tool_call",
  "agent.artifact",
  "agent.done",
  "agent.rerun",
  "agent.slow",
  "agent.fallback",
  "run.finished",
  "run.progress",
  "turn.classified",
  "turn.understood",
  ...LANE_EVENTS,
];

async function recover(runId: string, send: Dispatch<Action>, giveUpAfterMisses = RECOVER_ATTEMPTS) {
  let misses = 0;
  for (let attempt = 0; attempt < RECOVER_ATTEMPTS; attempt += 1) {
    try {
      const found = await fetchRun(runId);
      if (found.result) {
        send({ type: "result", runId, result: found.result });
        return;
      }
      if (found.status !== "running") break;
    } catch {
      // the backend may be back in a moment; a run it no longer knows (it restarted) is given up on soon
      misses += 1;
      if (misses >= giveUpAfterMisses) break;
    }
    await new Promise((resolve) => setTimeout(resolve, RECOVER_WAIT_MS));
  }
  send({ type: "run-ended", runId, status: "failed" });
}

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, initialState, load);
  const stateRef = useRef(state);
  stateRef.current = state;
  // Runs this window already follows. A turn sent while the first is still being planned arrives before React has
  // rendered that run, so the state alone cannot say whether it is new (founder re-test RW6).
  const followed = useRef(new Set<string>());
  const restoredTurnIds = useRef<ReadonlySet<string>>(new Set(state.turns.map((t) => t.id))).current;

  // A reload keeps the conversation and the open decision (founder review 17). Streaming text saves at most twice a second.
  useEffect(() => {
    const timer = setTimeout(() => save(state), 500);
    return () => clearTimeout(timer);
  }, [state]);

  // Live agent events for the whole window. A reconnect replays history; each run drops what it has already seen.
  useEffect(() => {
    if (typeof EventSource === "undefined") return;
    const source = new EventSource("/api/events");
    const onEvent = (raw: Event) => {
      try {
        dispatch({ type: "event", event: JSON.parse((raw as MessageEvent<string>).data) as AgentEvent });
      } catch {
        // a malformed frame must not take the panel down
      }
    };
    EVENT_TYPES.forEach((t) => source.addEventListener(t, onEvent));
    return () => source.close();
  }, []);

  const follow = useCallback((runId: string, message: string, card = true) => {
    followed.current.add(runId);
    dispatch({ type: "run", runId, message });
    if (card) dispatch({ type: "turn", turn: { id: `advisor-${runId}`, role: "advisor", runId } });
    void (async () => {
      try {
        const result = await streamRun(runId, (text) => dispatch({ type: "delta", runId, text }));
        if (result) {
          dispatch({ type: "result", runId, result });
          return;
        }
        dispatch({ type: "run-ended", runId, status: "cancelled" });
      } catch {
        // The stream broke (a dropped connection, a sleeping PC): the run goes on, and its result stays on the backend.
        await recover(runId, dispatch);
      }
    })();
  }, []);

  // After a reload, a run that was still working is followed through the backend until it has a result.
  useEffect(() => {
    unfinished(stateRef.current).forEach((runId) => void recover(runId, dispatch, 3));
  }, []);

  // Turns are accepted at once, even while the first is still being planned, and sent in order: the second turn of a
  // new conversation must reach the session the first one opened.
  const chain = useRef<Promise<void>>(Promise.resolve());
  // What the lane decided about a turn, typed or spoken (M5: the voice socket sends the same outcome).
  const adopt = useCallback(
    async (clean: string, outcome: TurnOutcome, voiced = false) => {
        const isNewSession = stateRef.current.sessionId === null;
        // Set at once, not on the next render: a turn chained right behind this one must join the same session,
        // not open a second one (and a second run) of its own.
        stateRef.current = { ...stateRef.current, sessionId: outcome.session_id };
        dispatch({ type: "session", id: outcome.session_id });
        const to = outcome.selected ?? outcome.talking_to; // F36: a meeting opened from Home has no seat selected
        if (to) dispatch({ type: "talking", agent: to === "advisor" ? null : to });
        // §11.15: who sits at the table comes from the floor's roster, with every outcome.
        const seats = seatsIn(outcome as unknown as Record<string, unknown>);
        if (seats !== undefined) dispatch({ type: "seats", seats });
        if (outcome.topic) dispatch({ type: "topic", topic: outcome.topic }); // F179
        // M7g-2a (brief item 1): an agreed discussion moves from Home to the boardroom, with the Advisor seated.
        if (outcome.go_to === "boardroom" && onHome()) window.location.hash = "#/boardroom";
        if (outcome.dropped) dispatch({ type: "drop", runId: outcome.dropped }); // §11.46: dropped by voice
        if (voiced && inMeeting(outcome as unknown as Record<string, unknown>)) {
          // F118 (third time, 8 Dec): the decision run began on Home ("Yes" to the deeper look) before any seat was
          // filled, so it was given a card then. Once its team sits at the table it is a meeting run: no card.
          const runIds = [outcome.run_id, stateRef.current.currentRunId].filter((id): id is string => Boolean(id));
          if (runIds.length) dispatch({ type: "uncard", runIds });
        }
        // M7g-2b (F50): a closed meeting empties the table; the next agreed team (or new run) sits down again.
        // §11.11: kept open is closed too (the team leaves); §11.13: continuing re-seats the same team.
        if (outcome.meeting === "closed" || outcome.meeting === "kept") dispatch({ type: "meeting", closed: true });
        else if (outcome.go_to || (outcome.started_run && !outcome.talking_to)) dispatch({ type: "meeting", closed: false });
        if (isNewSession && stateRef.current.quiet) {
          await setQuiet(outcome.session_id, true).catch(() => dispatch({ type: "quiet", quiet: false }));
        }
        const known =
          outcome.run_id === null ||
          outcome.run_id === stateRef.current.currentRunId ||
          Boolean(stateRef.current.runs[outcome.run_id]) ||
          followed.current.has(outcome.run_id);
        const started = newRun(outcome as unknown as Record<string, unknown>, known, !onHome());
        // An amendment or a queued question shows its own card, with the same words.
        // A question already queued gets no second card, so its reply ("already queued") is shown instead.
        const queuedBefore =
          outcome.queue_id !== null &&
          stateRef.current.turns.some((t) => t.role === "queued" && t.queueId === outcome.queue_id);
        // Founder W1 (2026-11-16): the same change said again gets its reminder again. Its card is already on screen
        // (one change, one card), so the reply is shown and the open card moves below it: never only an older card
        // that says "Restarted.".
        const amendedBefore =
          outcome.amendment_id !== null &&
          stateRef.current.turns.some((t) => t.role === "amendment" && t.amendmentId === outcome.amendment_id);
        if (outcome.reply && (!outcome.amendment_id || amendedBefore) && (!outcome.queue_id || queuedBefore)) {
          dispatch({
            type: "turn",
            turn: { id: `reply-${Date.now()}`, role: "lane", text: outcome.reply, kind: "reply" },
          });
          if (amendedBefore && outcome.amendment_id) dispatch({ type: "card-last", id: outcome.amendment_id });
        }
        // An offer answered in words, typed or spoken (M5 re-test R8): its card shows the answer, and a restarted
        // run is followed under the title its button would have given it, so the canvas shows the new figures.
        const answered = outcome.answered ?? null;
        let title = clean;
        if (answered) {
          const status = answered.accept ? "accepted" : "declined";
          const turns = stateRef.current.turns;
          if (answered.what === "amendment") {
            dispatch({ type: "amendment", id: answered.id, status });
            const offered = turns.find((t) => t.role === "amendment" && t.amendmentId === answered.id);
            const change = offered && offered.role === "amendment" ? offered.text : "";
            const before = stateRef.current.currentRunId
              ? stateRef.current.runs[stateRef.current.currentRunId]?.message
              : undefined;
            const root = before ? runTitle(before).split(" · changed: ")[0] : "";
            title = root && change ? `${root} · changed: ${change}` : change || clean;
          } else {
            dispatch({ type: "queue", id: answered.id, status });
            const offered = turns.find((t) => t.role === "queued" && t.queueId === answered.id);
            title = offered && offered.role === "queued" ? offered.text : clean;
          }
        }
        const card = answerCard(
          outcome as unknown as Record<string, unknown>,
          voiced,
          seatsIn(outcome as unknown as Record<string, unknown>) ?? stateRef.current.seats,
          !onHome(),
        );
        const table = outcome.open_meeting;
        const own = table && table.run_id === outcome.run_id && started === "follow" ? table.question : "";
        // F32: a meeting's run is followed under its own question ("Take that up" is no name for it)
        if (started !== "none" && outcome.run_id) follow(outcome.run_id, own || title, card && started === "card");
        if (table !== undefined) {
          dispatch({ type: "open-meeting", meeting: table });
          if (table && !stateRef.current.runs[table.run_id] && !followed.current.has(table.run_id)) follow(table.run_id, table.question, false);
        }
    },
    [follow],
  );

  const post = useCallback(
    async (clean: string) => {
      dispatch({ type: "sending", sending: true });
      dispatch({ type: "error", error: null });
      try {
        await adopt(clean, await postTurn(clean, stateRef.current.sessionId));
      } catch (err) {
        dispatch({ type: "error", error: err instanceof Error ? err.message : "Backend not reachable" });
      } finally {
        dispatch({ type: "sending", sending: false });
      }
    },
    [adopt],
  );

  const spoken = useCallback(
    (text: string, outcome: TurnOutcome) => {
      dispatch({ type: "turn", turn: { id: `you-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: "you", text } });
      void adopt(text, outcome, true);
    },
    [adopt],
  );

  const send = useCallback(
    (text: string) => {
      const clean = text.trim();
      if (!clean) return Promise.resolve();
      dispatch({ type: "turn", turn: { id: `you-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: "you", text: clean } });
      const next = chain.current.then(() => post(clean));
      chain.current = next.catch(() => undefined);
      return next;
    },
    [post],
  );

  const openThread = useCallback(
    (id: string, title: string) => {
      const shown = `Continue: ${title}`;
      dispatch({ type: "turn", turn: { id: `you-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: "you", text: shown } });
      const next = chain.current.then(async () => {
        dispatch({ type: "sending", sending: true });
        dispatch({ type: "error", error: null });
        try {
          await adopt(shown, await postOpenThread(id, stateRef.current.sessionId));
        } catch (err) {
          dispatch({ type: "error", error: err instanceof Error ? err.message : "Backend not reachable" });
        } finally {
          dispatch({ type: "sending", sending: false });
        }
      });
      chain.current = next.catch(() => undefined);
      return next;
    },
    [adopt],
  );

  const toggleQuiet = useCallback(async () => {
    const { sessionId, quiet } = stateRef.current;
    dispatch({ type: "quiet", quiet: !quiet });
    if (sessionId) await setQuiet(sessionId, !quiet).catch(() => dispatch({ type: "quiet", quiet }));
  }, []);

  const amendment = useCallback(
    async (id: string, accept: boolean) => {
      const { sessionId, turns } = stateRef.current;
      if (!sessionId) return;
      try {
        const answer = await answerAmendment(sessionId, id, accept);
        dispatch({ type: "amendment", id, status: accept ? "accepted" : "declined" });
        if (accept && answer.run_id) {
          const offered = turns.find((t) => t.role === "amendment" && t.amendmentId === id);
          const change = offered && offered.role === "amendment" ? offered.text : "";
          const before = answer.replaces ? stateRef.current.runs[answer.replaces]?.message : undefined;
          const root = before ? runTitle(before).split(" · changed: ")[0] : "";
          follow(answer.run_id, root ? `${root} · changed: ${change}` : change);
        }
      } catch (err) {
        dispatch({ type: "error", error: err instanceof Error ? err.message : "That offer has closed" });
      }
    },
    [follow],
  );

  const queued = useCallback(
    async (id: string, accept: boolean) => {
      const { sessionId, turns } = stateRef.current;
      if (!sessionId) return;
      try {
        const answer = await answerQueue(sessionId, id, accept);
        dispatch({ type: "queue", id, status: accept ? "accepted" : "declined" });
        if (accept && answer.run_id) {
          const offered = turns.find((t) => t.role === "queued" && t.queueId === id);
          follow(answer.run_id, offered && offered.role === "queued" ? offered.text : "");
        }
      } catch (err) {
        dispatch({ type: "error", error: err instanceof Error ? err.message : "That question is not on offer" });
      }
    },
    [follow],
  );

  const slow = useCallback(async (id: string, local: boolean) => {
    const turn = stateRef.current.turns.find((t) => t.role === "slow" && t.id === id);
    if (!turn || turn.role !== "slow") return;
    try {
      await (local ? continueOnLocal(turn.runId, turn.agentId) : keepWaiting(turn.runId, turn.agentId));
      dispatch({ type: "slow", id, status: local ? "local" : "waiting" });
    } catch (err) {
      dispatch({ type: "error", error: err instanceof Error ? err.message : "That agent has already finished" });
    }
  }, []);

  const value = useMemo<WorkspaceApi>(
    () => ({
      state,
      dispatch,
      send,
      openThread,
      follow,
      toggleQuiet,
      amendment,
      queued,
      slow,
      spoken,
      currentRun: state.currentRunId ? (state.runs[state.currentRunId] ?? null) : null,
      decisionRun: state.openMeeting
        ? meetingDecision(Object.values(state.runs), state.openMeeting)
        : openDecision(Object.values(state.runs), state.dropped ?? []),
      restoredTurnIds,
    }),
    [state, send, openThread, follow, toggleQuiet, amendment, queued, slow, spoken, restoredTurnIds],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useWorkspace(): WorkspaceApi {
  const value = useContext(Context);
  if (!value) throw new Error("useWorkspace outside WorkspaceProvider");
  return value;
}
