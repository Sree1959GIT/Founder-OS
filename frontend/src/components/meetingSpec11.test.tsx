import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import { seatedRun } from "@/lib/boardroom";
import { heardIn, VoiceClient, type VoiceLine } from "@/lib/voice";
import type { RunView } from "@/lib/workspace";

/** MEETING_SPEC §11 (founder re-test 5 Dec): G14 seats stay, G15 highlight on playback, G16 raised hands, the
 * Continue buttons of §11.12 and §11.13, and the charter on screen (§11.7). */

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
const ws = { closed: false, current: meeting as RunView | null, send: vi.fn(async () => undefined) };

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
    // §11.15: the floor's roster while the meeting is open.
    state: { turns: [], runs: { r1: meeting, r2: solo }, sending: false, meetingClosed: ws.closed, seats: ws.closed ? null : ["librarian", "financial_analyst", "devils_advocate"] },
    send: ws.send,
    currentRun: ws.current,
    decisionRun: meeting,
  }),
}));

beforeEach(() => {
  ws.closed = false;
  ws.current = meeting;
  Object.assign(voice, { voice: "listening", speaker: { id: "advisor", name: "Advisor" }, hands: [], kept: null, costAsk: "", charter: null });
  vi.clearAllMocks();
});
afterEach(() => vi.useRealTimers());

const table = () => within(screen.getByTestId("boardroom-table"));
const seatTypes = () => table().getAllByTestId("seat").map((s) => s.getAttribute("data-type"));

describe("G14 (§11.3): in an open meeting everyone stays seated", () => {
  it("a one-to-one answer keeps the meeting's team at the table", () => {
    ws.current = solo;
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", "librarian", "financial_analyst", "devils_advocate"]);
  });

  it("seatedRun: only a solo run in an open meeting keeps the team; closed, the table empties as before", () => {
    expect(seatedRun(solo, meeting, false)).toBe(meeting);
    expect(seatedRun(solo, meeting, true)).toBe(solo);
    expect(seatedRun(meeting, meeting, false)).toBe(meeting);
    expect(seatedRun(null, meeting, false)).toBe(meeting);
  });
});

describe("G15 (§11.4): the highlight follows the voice", () => {
  it("no face is highlighted while a line is being prepared, even with an agent at work", () => {
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(table().queryAllByTestId("speaking-tag")).toHaveLength(0);
    expect(document.querySelectorAll('[data-testid="seat"] [data-speaking="true"]')).toHaveLength(0);
  });

  it("the face of the line being heard is highlighted", () => {
    Object.assign(voice, { voice: "speaking", speaker: { id: "librarian", name: "Librarian" } });
    render(<BoardroomStage>{null}</BoardroomStage>);
    const speaking = table().getAllByTestId("seat").filter((s) => s.querySelector('[data-speaking="true"]'));
    expect(speaking.map((s) => s.getAttribute("data-type"))).toEqual(["librarian"]);
  });

  it("heardIn: a line waits for the audio queued before it", () => {
    expect(heardIn(5.5, 2, 0)).toBe(3500);
    expect(heardIn(1, 2, 0)).toBe(0);
    expect(heardIn(0, 0, 1200)).toBe(1200); // no audio clock yet: the backend's own timing
  });

  it("the voice client shows a line only when it is heard, and cut speech cancels lines not yet heard", () => {
    vi.useFakeTimers();
    const onSay = vi.fn();
    const client = new VoiceClient({ onSay } as never);
    const inner = client as unknown as { message: (m: Record<string, unknown>) => void; playCtx: unknown; nextTime: number; control: (m: unknown) => void };
    inner.control = () => undefined;
    inner.playCtx = { currentTime: 1, state: "running", resume: () => undefined };
    inner.nextTime = 3; // two seconds of audio still to play
    inner.message({ type: "say", lane: "answer", text: "Librarian, what do we know?", speaker: "advisor", name: "Advisor", hand: "devils_advocate" });
    expect(onSay).not.toHaveBeenCalled();
    vi.advanceTimersByTime(2000);
    expect(onSay).toHaveBeenCalledTimes(1);
    const line = onSay.mock.calls[0]?.[2] as VoiceLine;
    expect(line.hand).toBe("devils_advocate");
    inner.nextTime = 6;
    inner.message({ type: "say", lane: "answer", text: "Market Scout?", speaker: "advisor", name: "Advisor" });
    inner.message({ type: "interrupt" });
    vi.advanceTimersByTime(10000);
    expect(onSay).toHaveBeenCalledTimes(1); // never heard: never shown
  });

  it("B4-fix4 F39: while the sound is paused, the next speaker's face waits for the sound", () => {
    vi.useFakeTimers();
    const onSay = vi.fn();
    const client = new VoiceClient({ onSay } as never);
    const ctx = { currentTime: 1, state: "running", resume: () => Promise.resolve(), suspend: () => Promise.resolve() };
    const inner = client as unknown as { message: (m: Record<string, unknown>) => void; playCtx: unknown; nextTime: number };
    inner.playCtx = ctx;
    inner.nextTime = 3; // Priya still has two seconds to say
    inner.message({ type: "say", lane: "answer", text: "We can afford it.", speaker: "financial_analyst", name: "Financial Analyst" });
    inner.message({ type: "pause" }); // the owner made a sound
    vi.advanceTimersByTime(5000);
    expect(onSay).not.toHaveBeenCalled(); // George's face lit up here, over Priya's voice
    inner.message({ type: "resume" });
    ctx.currentTime = 3;
    vi.advanceTimersByTime(2100);
    expect(onSay).toHaveBeenCalledTimes(1);
  });
});

describe("G16 (§11.5): raised hands", () => {
  it("a raised hand shows ✋ on that face; tapping any face still talks to it", () => {
    Object.assign(voice, { hands: ["devils_advocate"] });
    render(<BoardroomStage>{null}</BoardroomStage>);
    const seats = table().getAllByTestId("seat");
    const raised = seats.filter((s) => within(s).queryByTestId("raised-hand"));
    expect(raised.map((s) => s.getAttribute("data-type"))).toEqual(["devils_advocate"]);
    const librarian = seats.find((s) => s.getAttribute("data-type") === "librarian");
    fireEvent.click(within(librarian as HTMLElement).getByTestId("seat-face"));
    expect(voice.talkTo).toHaveBeenCalledWith("librarian", "Librarian");
  });
});

describe("§11.7, §11.12, §11.13 on screen", () => {
  it("the charter card is on screen while the meeting is open, and gone once it closes", () => {
    voice.charter = { objective: "Should we open an office in Dubai?", decision_type: "one-way door", done_when: "x", time_box: "Quick", depth: "quick", constraints: [] };
    const { unmount } = render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.getByTestId("charter")).toBeInTheDocument();
    unmount();
    ws.closed = true;
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByTestId("charter")).not.toBeInTheDocument();
  });

  it("the cost check-in shows a highlighted Continue button beside the line", () => {
    Object.assign(voice, { costAsk: "We've used about ₹30 so far. Shall I continue?" });
    render(<BoardroomStage>{null}</BoardroomStage>);
    fireEvent.click(screen.getByTestId("continue-spend"));
    expect(voice.continueSpend).toHaveBeenCalled();
  });

  it("a meeting kept open offers Continue the meeting once the table is empty", () => {
    ws.closed = true;
    Object.assign(voice, { kept: { runId: "r1", objective: "Should we open an office in Dubai?" } });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.getByTestId("meet-team-again")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("continue-meeting"));
    expect(voice.continueMeeting).toHaveBeenCalled();
  });
});
