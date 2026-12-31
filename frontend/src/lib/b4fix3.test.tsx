import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { MuteButton } from "@/components/chat/VoiceControls";
import type { TurnOutcome } from "@/lib/api";
import { loadMic, MIC_KEY } from "@/lib/micPrefs";
import type { VoiceHandlers } from "@/lib/voice";
import { useVoice, VoiceProvider, type VoiceApi } from "@/lib/voiceContext";
import { meetingDecision, openDecision, type RunView } from "@/lib/workspace";

/** B4-fix3, the screen's part of the founder's 31 Dec findings: F31 mute, F32 the meeting shown, F35 the voice mode. */

let seats: string[] | null = null;
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({ state: { sessionId: null, quiet: false, seats }, spoken: vi.fn(), dispatch: vi.fn(), send: vi.fn() }),
}));
vi.mock("@/lib/audioUnlock", () => ({ unlockAudio: vi.fn() }));

class FakeClient {
  static last: FakeClient | null = null;
  mode = "ptt";
  muted = false;
  sentMuted: boolean[] = [];
  mutedAtStart = false;
  [other: string]: unknown;
  constructor(readonly on: VoiceHandlers) {
    FakeClient.last = this;
  }
  start = (_id: string | null, mode: string) => {
    this.mode = mode;
    this.mutedAtStart = this.muted;
    this.on.onState("listening");
    return Promise.resolve();
  };
  setMode = (mode: string) => void (this.mode = mode);
  setMuted = (muted: boolean) => {
    this.muted = muted;
    this.sentMuted.push(muted);
  };
  setQuiet = () => undefined;
  setDepth = () => undefined;
  talkTo = () => undefined;
  pttStart = () => undefined;
  pttEnd = () => undefined;
  stop = () => undefined;
}
vi.mock("@/lib/voice", async (orig) => ({
  ...(await orig<typeof import("@/lib/voice")>()),
  VoiceClient: function (on: VoiceHandlers) {
    return new FakeClient(on);
  },
}));

let api: VoiceApi;
function Probe() {
  api = useVoice();
  return null;
}
const open = () =>
  render(
    <VoiceProvider>
      <main data-voice-keys="">
        <Probe />
        <MuteButton />
      </main>
    </VoiceProvider>,
  );
const button = () => screen.getByTestId("mic-mute");
const press = () => act(async () => void fireEvent.click(button()));

beforeEach(() => {
  window.localStorage.removeItem(MIC_KEY);
  seats = null;
  FakeClient.last = null;
});
afterEach(cleanup);

describe("F31: one mute button, one state, kept over a reload", () => {
  it("turns the microphone on, mutes and unmutes", async () => {
    open();
    expect(button()).toHaveTextContent("Mic off");
    await press();
    expect(api.on).toBe(true);
    expect(FakeClient.last?.mode).toBe("duplex");
    expect(button()).toHaveTextContent(/^Mute$/);
    await press();
    expect(button()).toHaveTextContent("Muted");
    expect(button()).toHaveAttribute("aria-pressed", "true");
    expect(FakeClient.last?.muted).toBe(true);
    await press();
    expect(FakeClient.last?.muted).toBe(false);
  });

  it("muted stays muted after a reload, from the first moment of the microphone", async () => {
    open();
    await press();
    await press();
    cleanup(); // the page is loaded again
    open();
    expect(api.muted).toBe(true);
    await act(() => api.connect());
    expect(FakeClient.last?.mutedAtStart).toBe(true);
    expect(FakeClient.last?.sentMuted).toEqual([true]);
    expect(button()).toHaveTextContent("Muted");
  });
});

describe("F35: the voice mode is the owner's", () => {
  it("in a meeting, a tap on the face he already talks to never turns hands-free off", async () => {
    open();
    await act(() => api.talkTo("people_ops", "People & Ops"));
    seats = ["people_ops", "financial_analyst"];
    cleanup();
    open();
    await act(() => api.talkTo("people_ops", "People & Ops"));
    await act(() => api.talkTo("people_ops", "People & Ops"));
    expect(api.mode).toBe("duplex");
    expect(FakeClient.last?.mode).toBe("duplex");
  });

  it("is kept over a reload", async () => {
    open();
    await press();
    expect(loadMic().mode).toBe("duplex");
    cleanup();
    open();
    expect(api.mode).toBe("duplex");
  });

  it("Space let go in another window does not leave it on hold to talk", async () => {
    open();
    await press();
    await act(async () => void document.body.dispatchEvent(new KeyboardEvent("keydown", { code: "Space", key: " ", bubbles: true })));
    expect(api.mode).toBe("ptt");
    act(() => void window.dispatchEvent(new Event("blur")));
    expect(api.mode).toBe("duplex");
    expect(loadMic().mode).toBe("duplex");
  });
});

describe("B4-fix4, answer 4: a tap on a face never turns hands-free off, anywhere", () => {
  it("on Home, the same face again and again", async () => {
    seats = null;
    open();
    await act(() => api.talkTo("advisor", "Advisor"));
    await act(() => api.talkTo("advisor", "Advisor"));
    expect(api.mode).toBe("duplex");
    await act(() => api.talkTo("people_ops", "People & Ops"));
    await act(() => api.talkTo("people_ops", "People & Ops"));
    expect(api.mode).toBe("duplex");
    expect(api.talkingTo?.id).toBe("people_ops");
    expect(loadMic().mode).toBe("duplex");
  });
});

describe("B4-fix4 F36: the selected seat is the floor's, never one left from an earlier meeting", () => {
  it("a meeting continued from Home has no seat selected", async () => {
    open();
    await act(() => api.talkTo("people_ops", "People & Ops"));
    expect(api.talkingTo?.id).toBe("people_ops");
    const outcome = { session_id: "s", run_id: "r", go_to: "boardroom", meeting: "open", selected: "advisor" } as unknown as TurnOutcome;
    act(() => FakeClient.last?.on.onTurn("Continue: Hire a part-time CFO", outcome));
    expect(api.talkingTo).toBeNull();
  });

  it("a meeting that opens has no seat selected; one that goes on keeps it", async () => {
    open();
    await act(() => api.talkTo("people_ops", "People & Ops"));
    act(() => FakeClient.last?.on.onMeeting?.({ objective: "x" } as never, "people_ops"));
    expect(api.talkingTo?.id).toBe("people_ops");
    act(() => FakeClient.last?.on.onMeeting?.({ objective: "x" } as never, "advisor"));
    expect(api.talkingTo).toBeNull();
  });
});

describe("F32: the screen shows the meeting that is open", () => {
  const run = (id: string, message: string, startedAt: string, subject: string) =>
    ({ id, message, startedAt, decisionType: "one_way", frame: { type: "hire", subject } }) as unknown as RunView;
  const cfo = run("run_cfo", "Should we hire a part-time CFO?", "2026-12-31T10:00:00Z", "This hire");
  const dubai = run("run_dubai", "Should we open an office in Dubai?", "2026-12-31T11:00:00Z", "Dubai office");

  it("not the newest decision of another meeting", () => {
    expect(openDecision([cfo, dubai])?.id).toBe("run_dubai"); // what was shown on 31 Dec
    const meeting = { run_id: "run_cfo", topic: "Hire a part-time CFO", question: cfo.message };
    expect(meetingDecision([cfo, dubai], meeting)?.id).toBe("run_cfo");
    expect(meetingDecision([dubai], meeting)).toBeNull(); // its own run is still loading: nothing of Dubai's
    const changed = { ...cfo, id: "run_cfo2", message: `${cfo.message} · changed: two days a week`, startedAt: "2026-12-31T12:00:00Z" };
    expect(meetingDecision([cfo, dubai, changed], meeting)?.id).toBe("run_cfo2");
  });
});
