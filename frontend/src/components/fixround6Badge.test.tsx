import { act, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import type { PresenterCard } from "@/lib/voice";
import { initialState, reducer, type RunView } from "@/lib/workspace";

/** Fix round 6 (9 Dec), F146: a model switch is shown by the Advisor's face for about 4 s, never spoken. */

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
const TEAM = ["librarian", "financial_analyst", "market_scout", "devils_advocate"];
const ws = { current: meeting as RunView | null, seats: TEAM as string[] | null, closed: false, switching: null as { text: string; at: number } | null };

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
    state: { turns: [], runs: { r1: meeting }, sending: false, meetingClosed: ws.closed, seats: ws.seats, switching: ws.switching },
    send: vi.fn(),
    currentRun: ws.current,
    decisionRun: meeting,
  }),
}));

afterEach(() => {
  vi.useRealTimers();
  ws.switching = null;
});

const advisorSeat = (): HTMLElement => {
  const seat = within(screen.getByTestId("boardroom-table"))
    .getAllByTestId("seat")
    .find((s) => s.getAttribute("data-type") === "advisor");
  if (!seat) throw new Error("no Advisor seat");
  return seat;
};

describe("F146: switching is shown, not spoken", () => {
  it("the lane event becomes state, never a conversation turn", () => {
    const event = {
      type: "narration",
      run_id: "r1",
      ts: "2026-12-09T10:00:00Z",
      data: { text: "Switching to Gemini · gemini-3.8-flash", kind: "switching", chatter: true, session_id: "s1" },
    };
    const next = reducer({ ...initialState, sessionId: "s1" }, { type: "event", event } as never);
    expect(next.switching?.text).toBe("Switching to Gemini · gemini-3.8-flash");
    expect(next.turns).toHaveLength(0);
  });

  it("a badge by the Advisor's face for about 4 s, then gone", () => {
    vi.useFakeTimers();
    ws.switching = { text: "Switching to Gemini · gemini-3.8-flash", at: Date.now() };
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(within(advisorSeat()).getByTestId("switch-badge")).toHaveTextContent("Switching to Gemini · gemini-3.8-flash");
    // (the phone stage, hidden on a wide screen, shows the same badge under the Advisor)
    act(() => {
      vi.advanceTimersByTime(4100);
    });
    expect(screen.queryByTestId("switch-badge")).toBeNull();
  });
});
