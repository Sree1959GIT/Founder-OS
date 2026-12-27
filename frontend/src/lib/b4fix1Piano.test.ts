import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Piano, PIANO_URL, PIANO_VOLUME } from "@/lib/piano";
import { meetingQuiet, meetingSpeaks } from "@/lib/player";
import { VoiceClient } from "@/lib/voice";

/** B4-fix1 F16: the quiet piano while the team works stops at once when anyone is heard. Fakes only. */
const events: string[] = [];
let last: Playing | null = null;
const gains: number[] = [];

class Context {
  currentTime = 0;
  state = "running";
  destination = {};
  decodeAudioData = async () => ({ duration: 24 });
  createBuffer = () => ({ duration: 0.1, copyToChannel: () => undefined });
  createGain = () => ({
    gain: { setValueAtTime: (v: number) => gains.push(v), linearRampToValueAtTime: (v: number) => gains.push(v) },
    connect: () => undefined,
  });
  createBufferSource() {
    const source = {
      loop: false,
      buffer: null,
      onended: null,
      connect: () => undefined,
      disconnect: () => undefined,
      start: () => source.loop && events.push("play"),
      stop: () => source.loop && events.push("stop"),
    };
    return source;
  }
  suspend = async () => undefined;
  resume = async () => undefined;
}

const settle = () => new Promise((r) => setTimeout(r, 0));

describe("B4-fix1 F16: quiet piano", () => {
  beforeEach(() => {
    events.length = gains.length = 0;
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, arrayBuffer: async () => new ArrayBuffer(8) })));
  });
  afterEach(() => {
    last?.inside.message({ type: "music", on: false });
    meetingQuiet();
    vi.unstubAllGlobals();
  });

  /** A voice client whose socket has said "music on" and whose loop is playing. */
  async function playing() {
    const client = new VoiceClient({ onError: vi.fn(), onSay: vi.fn(), onState: vi.fn() } as never);
    const inside = client as unknown as {
      playCtx: unknown;
      message: (m: Record<string, unknown>) => void;
      play: (b: ArrayBuffer) => void;
    };
    inside.playCtx = new Context();
    inside.message({ type: "music", on: true });
    await settle();
    expect(events).toEqual(["play"]);
    last = { client, inside };
    return last;
  }

  it("plays the loop from this app, softly", async () => {
    await playing();
    expect(fetch).toHaveBeenCalledWith(PIANO_URL);
    expect(gains).toEqual([0, PIANO_VOLUME]);
    expect(PIANO_VOLUME).toBeLessThanOrEqual(0.1);
  });

  it.each([
    ["the backend says so", (c: Playing) => c.inside.message({ type: "music", on: false })],
    ["the owner starts to speak", (c: Playing) => c.inside.message({ type: "vad", speech: true })],
    ["the owner presses to speak", (c: Playing) => c.client.pttStart()],
    ["anyone is heard", (c: Playing) => c.inside.play(new Int16Array([1, 2]).buffer)],
    ["her speech is stopped", (c: Playing) => c.client.hush()],
    ["a voice sample plays", () => meetingSpeaks(() => undefined)],
  ])("stops at once when %s", async (_why, act) => {
    act(await playing());
    expect(events).toEqual(["play", "stop"]);
  });

  it("never starts while push-to-talk is held, or after a stop that came while it was loading", async () => {
    const { client, inside } = await playing();
    client.pttStart();
    inside.message({ type: "music", on: true });
    await settle();
    expect(events).toEqual(["play", "stop"]);
    events.length = 0;
    const piano = new Piano();
    void piano.start(new Context() as never);
    piano.stop();
    await settle();
    expect(events).toEqual([]);
  });

  it("no file, no music, no error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 404 })));
    const piano = new Piano();
    await expect(piano.start(new Context() as never)).resolves.toBeUndefined();
    expect(piano.playing).toBe(false);
  });
});

type Playing = {
  client: VoiceClient;
  inside: { message: (m: Record<string, unknown>) => void; play: (b: ArrayBuffer) => void };
};
