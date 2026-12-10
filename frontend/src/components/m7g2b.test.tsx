import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage, CLOSE_WORDS } from "@/components/boardroom/Boardroom";
import { ResizeHandle } from "@/components/layout/ResizeHandle";
import { FULL_ROSTER, figureClass } from "@/lib/boardroom";
import { BOOT_KEY, STORAGE_KEY } from "@/lib/persist";
import { spread } from "@/lib/priorities";
import { onBoot } from "@/lib/restart";
import type { RunView } from "@/lib/workspace";

/** M7g-2b, "the meeting": Close meeting and the empty table (F50), Continue the intros (F47), F38, F39, F41, F43. */

const api = vi.hoisted(() => ({
  fetchOpening: vi.fn(async () => ({ text: "Welcome to the boardroom.", ask_name: false })),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), ...api }));

const agents = {
  a0: { id: "a0", type: "market_scout", name: "Market Scout", status: "done", is_cloud: false, provider: "ollama", startedAt: "2026-12-04T10:00:00Z" },
  a1: { id: "a1", type: "financial_analyst", name: "Financial Analyst", status: "done", is_cloud: false, provider: "ollama", startedAt: "2026-12-04T10:01:00Z" },
};
const run = { id: "r1", message: "Should we open a Dubai office?", status: "done", order: ["a0", "a1"], agents, proposedTeam: [], answer: "", turns: [] } as unknown as RunView;
const ws = { closed: false, send: vi.fn(async () => undefined) };

const voice = {
  voice: "listening",
  on: true,
  mode: "duplex",
  talkingTo: null,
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
};
vi.mock("@/lib/voiceContext", async (orig) => ({ ...(await orig<typeof import("@/lib/voiceContext")>()), useVoice: () => voice }));
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({
    // §11.15: the floor's roster while the meeting is open; after close, none (the full roster shows).
    state: { turns: [], runs: { r1: run }, sending: false, meetingClosed: ws.closed, seats: ws.closed ? null : run.order.map((id) => run.agents[id]?.type ?? id) },
    send: ws.send,
    currentRun: run,
    decisionRun: null,
  }),
}));

beforeEach(() => {
  ws.closed = false;
  Object.assign(voice, { on: true, introLeft: [], introducing: false });
  voice.sendText.mockImplementation(() => true);
  vi.clearAllMocks();
});

const seatTypes = () => within(screen.getByTestId("boardroom-table")).getAllByTestId("seat").map((s) => s.getAttribute("data-type"));

describe("F50: closing the meeting", () => {
  it("Close meeting says the words aloud through the voice", () => {
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", "market_scout", "financial_analyst"]);
    fireEvent.click(screen.getByTestId("close-meeting"));
    expect(voice.sendText).toHaveBeenCalledWith(CLOSE_WORDS);
    expect(ws.send).not.toHaveBeenCalled();
  });

  it("F58: a double click (or more) closes once", () => {
    render(<BoardroomStage>{null}</BoardroomStage>);
    const button = screen.getByTestId("close-meeting");
    fireEvent.click(button);
    fireEvent.click(button);
    fireEvent.click(button);
    expect(voice.sendText).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("close-meeting")).toBeDisabled();
  });

  it("with voice off, Close meeting is sent as a typed turn", () => {
    voice.sendText.mockImplementation(() => false);
    render(<BoardroomStage>{null}</BoardroomStage>);
    fireEvent.click(screen.getByTestId("close-meeting"));
    expect(ws.send).toHaveBeenCalledWith(CLOSE_WORDS);
  });

  it("once closed, the meeting's team leaves the table: the full roster shows again (§11.15)", () => {
    ws.closed = true;
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(seatTypes()).toEqual(["advisor", ...FULL_ROSTER]);
    expect(screen.queryByTestId("close-meeting")).not.toBeInTheDocument();
  });
});

describe("F47: after Skip intro", () => {
  it("offers Continue the intros, with a smaller From the beginning", () => {
    Object.assign(voice, { introLeft: ["financial_analyst"] });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(screen.queryByTestId("meet-team-again")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("continue-intros"));
    expect(voice.continueIntros).toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("intros-from-start"));
    expect(voice.meetTeam).toHaveBeenCalled();
  });
});

describe("F38: option-card figures", () => {
  it("never split inside a number, and step down a size when long", () => {
    for (const text of ["$5,000", "$255,344.27", "₹1,25,00,000.00"]) {
      expect(figureClass(text)).toContain("whitespace-nowrap");
      expect(figureClass(text)).not.toContain("overflow-wrap");
    }
    expect(figureClass("$5,000")).toContain("text-[13px]");
    expect(figureClass("₹1,25,00,000.00")).toContain("text-[11px]");
  });
});

// jsdom has no PointerEvent: without it a press carries no button, so the edge would ignore it.
if (typeof window.PointerEvent === "undefined") {
  class PointerEventPolyfill extends MouseEvent {
    pointerId = 1;
  }
  window.PointerEvent = PointerEventPolyfill as unknown as typeof PointerEvent;
}

describe("F39: double-click a panel edge", () => {
  const props = { side: "left" as const, label: "Advisor panel width", width: 400, min: 280, max: 600, onResize: vi.fn(), onReset: vi.fn() };

  it("two quick presses reset the size, even when the browser sends no dblclick", () => {
    const onReset = vi.fn();
    render(<ResizeHandle {...props} onReset={onReset} />);
    const edge = screen.getByTestId("resize-left");
    fireEvent.pointerDown(edge, { button: 0, clientX: 100 });
    fireEvent.pointerUp(window);
    fireEvent.pointerDown(edge, { button: 0, clientX: 101 });
    expect(onReset).toHaveBeenCalledTimes(1);
    fireEvent.doubleClick(edge); // a browser that also sends dblclick: still one reset
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it("a dblclick on its own resets too", () => {
    const onReset = vi.fn();
    render(<ResizeHandle {...props} onReset={onReset} />);
    fireEvent.doubleClick(screen.getByTestId("resize-left"));
    expect(onReset).toHaveBeenCalledTimes(1);
  });
});

describe("F41: unscored bubbles never hide each other", () => {
  it("bubbles on the same spot are spread on a ring; a lone one stays where it is", () => {
    const at = spread([
      { name: "A", x: 0.5, y: 0.5 },
      { name: "B", x: 0.5, y: 0.5 },
      { name: "C", x: 0.5, y: 0.5 },
      { name: "D", x: 0.9, y: 0.2 },
    ]);
    expect(at.D).toEqual({ x: 0.9, y: 0.2 });
    const middle = ["A", "B", "C"].map((n) => at[n] ?? { x: 0.5, y: 0.5 });
    middle.forEach((a, i) =>
      middle.slice(i + 1).forEach((b) => {
        expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(0.1); // apart by more than a bubble on a 420 px board
      }),
    );
  });
});

describe("F43: after a backend restart", () => {
  it("the tab drops the old meeting and reloads", () => {
    window.localStorage.clear();
    const reload = vi.fn();
    expect(onBoot("aaa", reload)).toBe(false); // first sight: remembered
    expect(onBoot("aaa", reload)).toBe(false); // the same backend
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ turns: [], runs: {} }));
    expect(onBoot("bbb", reload)).toBe(true); // restarted
    expect(reload).toHaveBeenCalledTimes(1);
    expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(window.localStorage.getItem(BOOT_KEY)).toBe("bbb");
    expect(onBoot(undefined, reload)).toBe(false); // an older backend without a boot id: nothing happens
  });
});
