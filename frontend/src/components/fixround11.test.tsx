import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import { reducer, initialState, type RunView } from "@/lib/workspace";

/** Fix round 11 (founder test 10 Dec on 18cd4bb): F169 the table after "Yeah. Prepare the memo." keeps the agreed
 * team (plus the agents the owner added) and the Memo Writer, never every agent in the catalogue; F179 a one-to-one
 * after the meeting keeps that meeting's decision as the table's topic (never "Your next decision"). */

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

describe("F169: the memo after the close keeps the agreed team and the Memo Writer", () => {
  it("the closed meeting's memo table is what is seated (never data-seats=11)", () => {
    // The backend's outcome for "Yeah. Prepare the memo.": meeting "closed", seats the agreed team (Regulatory & Tax
    // added by the owner) and the Memo Writer. Voice and typed both dispatch these two, in this order.
    let state = reducer(initialState, { type: "seats", seats: [...AGREED, "regulatory_tax", "memo_writer"] });
    state = reducer(state, { type: "meeting", closed: true });
    Object.assign(ws, { closed: state.meetingClosed, seats: state.seats });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(table()).toHaveAttribute("data-seats", String(1 + AGREED.length + 2));
    expect(seatTypes()).toEqual(["advisor", ...AGREED, "regulatory_tax", "memo_writer"]);
    for (const never of ["people_ops", "revenue_customer", "prioritiser", "perspective_lens"]) expect(seatTypes()).not.toContain(never);
  });

  it("a plain close (no memo table) still empties the table to the full roster, as before", () => {
    Object.assign(ws, { closed: true, seats: null });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(table()).toHaveAttribute("data-seats", "11");
  });
});

describe("F179: a one-to-one after the meeting keeps that meeting's decision as the topic", () => {
  it("no decision run on screen: the topic the backend sends, never 'Your next decision'", () => {
    const state = reducer(initialState, { type: "topic", topic: "Should we open an office in Dubai?" });
    Object.assign(ws, { closed: true, seats: null, decision: null, current: solo, topic: state.topic });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByText("Your next decision")).toBeNull();
    expect(screen.getAllByText(/Dubai/i).length).toBeGreaterThan(0);
  });
});
