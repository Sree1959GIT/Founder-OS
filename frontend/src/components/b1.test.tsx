import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import { reducer, initialState, type RunView } from "@/lib/workspace";

/** B1 of Context & deliberation (design part 1, part 8 b and d): the boardroom draws exactly the situation record's
 * seats, which the backend sends with every outcome, lane event and (for an agent joining) the line announcing it.
 * The screen has no seat logic of its own: no full roster after a close, no seat for whoever happens to speak. */

const api = vi.hoisted(() => ({
  fetchOpening: vi.fn(async () => ({ text: "Welcome to the boardroom.", ask_name: false })),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), ...api }));

const agent = (id: string, type: string, name: string, status = "done") => ({ id, type, name, status, is_cloud: false, provider: "ollama", startedAt: "2026-12-05T10:00:00Z" });
const team = {
  a0: agent("a0", "librarian", "Librarian"),
  a1: agent("a1", "financial_analyst", "Financial Analyst", "running"),
  a2: agent("a2", "devils_advocate", "Devil's Advocate"),
};
const meeting = { id: "r1", message: "Should we open an office in Dubai?", status: "done", order: ["a0", "a1", "a2"], agents: team, proposedTeam: [], answer: "", turns: [] } as unknown as RunView;
const solo = { id: "r2", message: "What did we decide last time?", status: "running", order: ["s0"], agents: { s0: agent("s0", "librarian", "Librarian", "running") }, proposedTeam: [], answer: "", turns: [] } as unknown as RunView;
const AGREED = ["librarian", "financial_analyst", "market_scout", "devils_advocate"];
const ws = {
  closed: false,
  current: meeting as RunView | null,
  decision: meeting as RunView | null,
  seats: AGREED as string[] | null,
  topic: undefined as string | undefined,
  send: vi.fn(async () => undefined),
};

const voice = {
  voice: "listening",
  on: true,
  mode: "duplex",
  talkingTo: null as { id: string; name: string } | null,
  talkTo: vi.fn(),
  hush: vi.fn(),
  skip: vi.fn(),
  joinIn: vi.fn(),
  skipIntro: vi.fn(),
  meetTeam: vi.fn(),
  introLeft: [] as string[],
  continueIntros: vi.fn(),
  sendText: vi.fn(() => true),
  greet: vi.fn(),
  speaker: { id: "advisor", name: "Advisor" },
  introTeam: [] as string[],
  joined: [] as string[],
  introducing: false,
  note: "",
  muted: false,
  toggleMute: vi.fn(),
  disconnect: vi.fn(),
  saying: "",
  heard: "",
  lastHeard: "",
  missed: false,
  unsure: "",
  error: null,
  turn: null,
  barge: null,
  charter: null as unknown,
  hands: [] as string[],
  kept: null as { runId: string; objective: string } | null,
  continueMeeting: vi.fn(),
  costAsk: "",
  continueSpend: vi.fn(),
};
vi.mock("@/lib/voiceContext", async (orig) => ({ ...(await orig<typeof import("@/lib/voiceContext")>()), useVoice: () => voice }));
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({
    state: { turns: [], runs: ws.decision ? { r1: meeting, r2: solo } : { r2: solo }, sending: false, meetingClosed: ws.closed, seats: ws.seats, topic: ws.topic },
    send: ws.send,
    currentRun: ws.current,
    decisionRun: ws.decision,
  }),
}));

beforeEach(() => {
  Object.assign(ws, { closed: false, current: meeting, decision: meeting, seats: AGREED, topic: undefined });
  Object.assign(voice, { voice: "listening", speaker: { id: "advisor", name: "Advisor" }, hands: [], kept: null, costAsk: "", charter: null });
  vi.clearAllMocks();
});

const table = () => screen.getByTestId("boardroom-table");
const seatTypes = () => within(table()).getAllByTestId("seat").map((s) => s.getAttribute("data-type"));

describe("B1: the seats are the record's", () => {
  it("part 8 b: a one-to-one after a closed meeting seats only its agent (never data-seats=11)", () => {
    let state = reducer(initialState, { type: "meeting", closed: true });
    state = reducer(state, { type: "seats", seats: ["devils_advocate"] });
    Object.assign(ws, { closed: state.meetingClosed, seats: state.seats, decision: null, current: solo });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(table()).toHaveAttribute("data-seats", "2");
    expect(seatTypes()).toEqual(["advisor", "devils_advocate"]);
  });

  it("part 8 d: an agent who speaks before its seat is in the record is not seated by the screen", () => {
    Object.assign(voice, { voice: "speaking", speaker: { id: "prioritiser", name: "Prioritiser" } });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", ...AGREED]);
    expect(seatTypes()).not.toContain("prioritiser");
  });

  it("the room at rest is the record's list too", () => {
    Object.assign(ws, { seats: ["financial_analyst", "people_ops"], decision: null, current: null });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", "financial_analyst", "people_ops"]);
  });
});
