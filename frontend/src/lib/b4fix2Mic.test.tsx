import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { VoiceHandlers } from "@/lib/voice";
import { useVoice, VoiceProvider, type VoiceApi } from "@/lib/voiceContext";

/** B4-fix2 F21: after Mute and unmute the mic is live again, hands-free, on every page, with no other click. */

const dispatch = vi.fn();
const spoken = vi.fn();
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({ state: { sessionId: null, quiet: false }, spoken, dispatch, send: vi.fn() }),
}));

/** What the browser would send: nothing while muted; else what is said hands-free, or while a button is held. */
class FakeClient {
  static last: FakeClient;
  mode = "ptt";
  muted = false;
  held = false;
  calls: string[] = [];
  constructor(readonly on: VoiceHandlers) {
    FakeClient.last = this;
  }
  start = (_id: string | null, mode: string) => {
    this.mode = mode;
    this.on.onState("listening");
    return Promise.resolve();
  };
  setMode = (mode: string) => void (this.mode = mode);
  setMuted = (muted: boolean) => void (this.muted = muted);
  pttStart = () => void (this.held = true);
  pttEnd = () => void (this.held = false);
  joinIn = () => void this.calls.push("join_in");
  raiseHand = () => void this.calls.push("raise_hand");
  talkTo = (agent: string) => void this.calls.push(agent);
  live = () => !this.muted && (this.mode === "duplex" || this.held);
  [other: string]: unknown;
  setQuiet = () => undefined;
  setDepth = () => undefined;
  leftBoardroom = () => undefined;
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
const client = () => FakeClient.last;
const says = (text: string) => act(() => client().on.onTurn(text, {} as never));
const goTo = (hash: string) =>
  act(() => {
    window.location.hash = hash;
    window.dispatchEvent(new Event("hashchange"));
  });
const space = (type: "keydown" | "keyup") =>
  act(async () => void document.body.dispatchEvent(new KeyboardEvent(type, { code: "Space", key: " ", bubbles: true, cancelable: true })));

const open = () =>
  render(
    <VoiceProvider>
      <main data-voice-keys="">
        <Probe />
      </main>
    </VoiceProvider>,
  );
afterEach(cleanup);

describe("F21: unmuted means listening", () => {
  beforeEach(async () => {
    window.location.hash = "#/boardroom";
    open();
    await act(() => api.talkTo("advisor", "Meera"));
    expect(client().live()).toBe(true);
    act(() => api.toggleMute());
    expect(client().live()).toBe(false);
  });

  it("whatever was pressed while muted (her face, to be heard)", async () => {
    await act(() => api.talkTo("advisor", "Meera"));
    if (api.muted) act(() => api.toggleMute());
    expect(client().live()).toBe(true);
    says("What is our runway?");
    goTo("#/");
    expect(client().live()).toBe(true);
    says("And our burn?");
    expect(client().live()).toBe(true);
    goTo("#/boardroom");
    expect(client().live()).toBe(true);
  });

  it("Space held while muted", async () => {
    await space("keydown");
    await space("keyup");
    if (api.muted) act(() => api.toggleMute());
    for (const page of ["#/", "#/boardroom"]) {
      goTo(page);
      says("Go on");
      expect(client().live()).toBe(true);
      expect(api.mode).toBe("duplex");
    }
  });

  it("Join in while muted opens the mic: she gives a floor that can be heard", async () => {
    await act(() => api.joinIn());
    expect(client().live()).toBe(true);
    expect(api.muted).toBe(false);
    says("I have a point");
    expect(client().live()).toBe(true);
  });

  it("Space held to talk goes back to hands-free when it is let go", async () => {
    act(() => api.toggleMute());
    await space("keydown");
    expect(client().live()).toBe(true);
    await space("keyup");
    says("One thing");
    expect(client().live()).toBe(true);
  });
});

it("F21: voice turned on by Join in stays hands-free after the first turn", async () => {
  open();
  await act(() => api.joinIn());
  says("I have a point");
  expect(client().live()).toBe(true);
});
