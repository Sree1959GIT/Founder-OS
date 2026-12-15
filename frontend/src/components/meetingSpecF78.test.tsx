import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import { rosterSeats } from "@/lib/boardroom";
import { presenterCard, VoiceClient, type PresenterCard, type VoiceLine } from "@/lib/voice";
import type { AgentEvent } from "@/lib/api";
import { initialState, reducer, seatsIn, type RunView } from "@/lib/workspace";

/** MEETING_SPEC §11.14–11.19 (founder re-test 5 Dec afternoon): G23 seats from the floor's roster (F79), G26 the
 * presenter card (F81), G27 leaving the boardroom (F83). */

const api = vi.hoisted(() => ({
  fetchOpening: vi.fn(async () => ({ text: "Welcome to the boardroom.", ask_name: false })),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), ...api }));

const agent = (id: string, type: string, name: string, status = "done") => ({ id, type, name, status, is_cloud: false, provider: "ollama", startedAt: "2026-12-05T10:00:00Z" });
const meeting = {
  id: "r1",
  message: "Should we open an office in Dubai?",
  status: "done",
  order: ["a0", "a1", "a2", "a3"],
  agents: {
    a0: agent("a0", "librarian", "Librarian"),
    a1: agent("a1", "financial_analyst", "Financial Analyst"),
    a2: agent("a2", "market_scout", "Market Scout"),
    a3: agent("a3", "devils_advocate", "Devil's Advocate"),
  },
  proposedTeam: [],
  answer: "",
  turns: [],
} as unknown as RunView;
const solo = (type: string, name: string) =>
  ({ id: `s-${type}`, message: "Who are our rivals there?", status: "running", order: ["s0"], agents: { s0: agent("s0", type, name, "thinking") }, proposedTeam: [{ id: "s0", type, name }], answer: "", turns: [] }) as unknown as RunView;
const TEAM = ["librarian", "financial_analyst", "market_scout", "devils_advocate"];
const ws = { current: meeting as RunView | null, seats: TEAM as string[] | null, closed: false };

const CARD: PresenterCard = {
  speaker: "financial_analyst",
  title: "Financial Analyst",
  figures: [{ label: "Runway", value: 14.3, unit: "months" }],
  source: "ledger.csv (2026-08..2026-10)",
  points: ["We can afford a small office if local rents stay flat.", "Our cash position is steady this quarter."],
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
  raiseHand: vi.fn(),
  handUp: false,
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
  presenting: null as PresenterCard | null,
  kept: null as { runId: string; objective: string } | null,
  continueMeeting: vi.fn(),
  costAsk: "",
  continueSpend: vi.fn(),
};
vi.mock("@/lib/voiceContext", async (orig) => ({ ...(await orig<typeof import("@/lib/voiceContext")>()), useVoice: () => voice }));
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({
    state: { turns: [], runs: { r1: meeting, ...(ws.current && ws.current !== meeting ? { r2: ws.current } : {}) }, sending: false, meetingClosed: ws.closed, seats: ws.seats },
    send: vi.fn(),
    currentRun: ws.current,
    decisionRun: meeting,
  }),
}));

beforeEach(() => {
  ws.current = meeting;
  ws.seats = TEAM;
  ws.closed = false;
  Object.assign(voice, { voice: "listening", speaker: { id: "advisor", name: "Advisor" }, presenting: null, hands: [], handUp: false });
});

const seatTypes = () => within(screen.getByTestId("boardroom-table")).getAllByTestId("seat").map((s) => s.getAttribute("data-type"));

describe("G23 (§11.15, F79): seats come from the floor's roster, never from the run that is speaking", () => {
  it("a one-to-one with Market Scout keeps the whole agreed team seated", () => {
    ws.current = solo("market_scout", "Market Scout");
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", ...TEAM]);
  });

  it("a hand-over to an agent outside the team's runs still seats exactly the roster", () => {
    ws.current = solo("devils_advocate", "Devil's Advocate");
    Object.assign(voice, { voice: "speaking", speaker: { id: "devils_advocate", name: "Devil's Advocate" } });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", ...TEAM]);
    // Only the speaker is highlighted.
    const tags = within(screen.getByTestId("boardroom-table")).getAllByTestId("speaking-tag");
    expect(tags).toHaveLength(1);
    expect(tags[0]?.closest("[data-testid=seat]")).toHaveAttribute("data-type", "devils_advocate");
  });

  it("a member the owner removed is not seated; brought back, it is", () => {
    ws.seats = TEAM.filter((t) => t !== "market_scout");
    const { unmount } = render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", "librarian", "financial_analyst", "devils_advocate"]);
    unmount();
    ws.seats = TEAM;
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", ...TEAM]);
  });

  it("outside a meeting, with no record yet, the boardroom is empty but for Meera (B3-fix2 item 24)", () => {
    ws.seats = null;
    ws.current = solo("market_scout", "Market Scout");
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor"]);
    expect(rosterSeats(undefined)).toEqual([]);
  });

  it("the seats follow every lane event and every outcome (the reducer)", () => {
    const withSession = { ...initialState, sessionId: "s1" };
    const event = (seats: string[] | null, seq: number): AgentEvent =>
      ({ type: "narration", run_id: "r1", seq, data: { session_id: "s1", text: "Market Scout?", seats } }) as unknown as AgentEvent;
    let state = reducer(withSession, { type: "event", event: event(TEAM, 1) });
    expect(state.seats).toEqual(TEAM);
    state = reducer(state, { type: "event", event: event(null, 2) });
    // B1b (item 5, design part 1): no list changes nothing; the record's own list (the room at rest included) is sent
    expect(state.seats).toEqual(TEAM);
    state = reducer(state, { type: "seats", seats: ["librarian"] });
    expect(state.seats).toEqual(["librarian"]);
    expect(seatsIn({ reply: "" })).toBeUndefined(); // an older message says nothing about the seats
  });
});

describe("G26 (§11.18, F81): the presenter card", () => {
  it("shows the speaker's engine figures, source and points beside its face while its line is heard", () => {
    Object.assign(voice, { voice: "speaking", speaker: { id: "financial_analyst", name: "Financial Analyst" }, presenting: CARD });
    render(<BoardroomStage>{null}</BoardroomStage>);
    const card = within(screen.getByTestId("boardroom-table")).getByTestId("presenter-card");
    expect(card).toHaveAttribute("data-shown", "true");
    expect(card).toHaveAttribute("data-speaker", "financial_analyst");
    expect(within(card).getByTestId("presenter-figures")).toHaveTextContent("Runway14.30 mo");
    expect(within(card).getByTestId("presenter-source")).toHaveTextContent("Source: ledger.csv (2026-08..2026-10)");
    expect(within(card).getAllByRole("listitem")).toHaveLength(2);
  });

  it("is not shown while another face speaks, nor once the voice has stopped", () => {
    Object.assign(voice, { voice: "speaking", speaker: { id: "advisor", name: "Advisor" }, presenting: CARD });
    const { unmount } = render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByTestId("presenter-card")).not.toBeInTheDocument();
    unmount();
    Object.assign(voice, { voice: "listening", speaker: { id: "financial_analyst", name: "Financial Analyst" }, presenting: CARD });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByTestId("presenter-card")).not.toBeInTheDocument();
  });

  it("arrives on the say line and is shown when that line is heard", () => {
    vi.useFakeTimers();
    try {
      const onSay = vi.fn();
      const client = new VoiceClient({ onSay } as never);
      const inner = client as unknown as { message: (m: Record<string, unknown>) => void; playCtx: unknown; nextTime: number; control: (m: unknown) => void };
      inner.control = () => undefined;
      inner.playCtx = { currentTime: 1, state: "running", resume: () => undefined };
      inner.nextTime = 2;
      inner.message({ type: "say", lane: "answer", text: CARD.points[0], speaker: "financial_analyst", name: "Financial Analyst", card: CARD });
      expect(onSay).not.toHaveBeenCalled(); // not yet heard
      vi.advanceTimersByTime(1000);
      const line = onSay.mock.calls[0]?.[2] as VoiceLine;
      expect(line.card?.figures[0]?.value).toBe(14.3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("a malformed card is never shown; at most three points", () => {
    expect(presenterCard({ speaker: "x" })).toBeNull();
    expect(presenterCard("nope")).toBeNull();
    expect(presenterCard({ speaker: "x", points: ["a", "b", "c", "d"] })?.points).toEqual(["a", "b", "c"]);
  });
});

describe("G27 (§11.19, F83): leaving the boardroom", () => {
  it("the voice client tells the backend", () => {
    const client = new VoiceClient({} as never);
    const sent: unknown[] = [];
    (client as unknown as { control: (m: unknown) => void }).control = (m) => sent.push(m);
    client.leftBoardroom();
    expect(sent).toEqual([{ type: "left_boardroom" }]);
  });
});

describe("§11.34 (F109): the presenter card is a small slide", () => {
  it("shows a headline, one key figure and short bullets", () => {
    const slide: PresenterCard = { ...CARD, headline: "We can afford a small office", figures: [...CARD.figures, { label: "Burn", value: 50000, unit: "USD" }], points: ["Cash is steady this quarter"] };
    Object.assign(voice, { voice: "speaking", speaker: { id: "financial_analyst", name: "Financial Analyst" }, presenting: slide });
    render(<BoardroomStage>{null}</BoardroomStage>);
    const card = within(screen.getByTestId("boardroom-table")).getByTestId("presenter-card");
    expect(within(card).getByTestId("presenter-headline")).toHaveTextContent("We can afford a small office");
    expect(within(card).getByTestId("presenter-figures")).toHaveTextContent("Runway14.30 mo");
    expect(within(card).getByTestId("presenter-figures")).not.toHaveTextContent("Burn"); // the key figure only
    expect(within(card).getAllByRole("listitem")).toHaveLength(1);
    expect(presenterCard({ speaker: "x", headline: "Only a headline" })?.headline).toBe("Only a headline");
  });
});

describe("§11.35 (F110): the owner raises a hand", () => {
  it("the Raise hand button asks for the floor, and the hand shows on the owner's place while it is up", () => {
    const { rerender } = render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByTestId("owner-hand")).not.toBeInTheDocument();
    screen.getByTestId("raise-hand").click();
    expect(voice.raiseHand).toHaveBeenCalled();
    Object.assign(voice, { handUp: true });
    rerender(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.getByTestId("owner-hand")).toHaveTextContent("You have your hand up");
    expect(screen.getByTestId("raise-hand")).toHaveAttribute("aria-pressed", "true");
  });
});
