import { afterEach, describe, expect, it, vi } from "vitest";

import { VoiceClient } from "@/lib/voice";

/** F51: tapping the Advisor's face on Home turns voice on and asks for the greeting at once, while the browser
 * is still asking for the microphone. The greeting must wait for the socket instead of being dropped. */

class FakeSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static last: FakeSocket | null = null;
  readyState = FakeSocket.CONNECTING;
  binaryType = "";
  sent: string[] = [];
  onmessage: ((e: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(public url: string) {
    FakeSocket.last = this;
  }
  send(text: string) {
    this.sent.push(text);
  }
  close() {
    this.readyState = FakeSocket.CLOSED;
  }
  /** The backend says hello. */
  ready() {
    this.readyState = FakeSocket.OPEN;
    this.onmessage?.({ data: JSON.stringify({ type: "ready", session_id: "s1", status: {} }) });
  }
}

class FakeContext {
  audioWorklet = { addModule: async () => undefined };
  createMediaStreamSource() {
    return { connect: () => undefined };
  }
  close() {
    return Promise.resolve();
  }
}

const handlers = () => ({
  onState: vi.fn(),
  onReady: vi.fn(),
  onPartial: vi.fn(),
  onTranscript: vi.fn(),
  onMissed: vi.fn(),
  onUnsure: vi.fn(),
  onTurn: vi.fn(),
  onSay: vi.fn(),
  onJoinIn: vi.fn(),
  onHushed: vi.fn(),
  onMeet: vi.fn(),
  onIntroSkipped: vi.fn(),
  onTurnMetric: vi.fn(),
  onBargeIn: vi.fn(),
  onLevel: vi.fn(),
  onError: vi.fn(),
});

function stubBrowser() {
  let allow: (s: MediaStream) => void = () => undefined;
  const asked = new Promise<MediaStream>((resolve) => (allow = resolve));
  vi.stubGlobal("navigator", { mediaDevices: { getUserMedia: () => asked } });
  vi.stubGlobal("AudioContext", FakeContext);
  vi.stubGlobal("AudioWorkletNode", class { port = { onmessage: null }; });
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
  return () => allow({ getTracks: () => [] } as unknown as MediaStream);
}

afterEach(() => {
  vi.unstubAllGlobals();
  FakeSocket.last = null;
});

describe("F51: the greeting asked for while the mic is being allowed", () => {
  it("is sent once the socket is ready, not dropped", async () => {
    const allow = stubBrowser();
    const client = new VoiceClient(handlers() as never);
    const started = client.start(null, "duplex");
    client.greet(9, "home"); // tap on her face: voice on and the greeting, before the mic is allowed
    allow();
    await started;
    const socket = FakeSocket.last;
    if (!socket) throw new Error("no socket opened");
    expect(socket.sent).toEqual([]);
    socket.ready();
    expect(socket.sent.map((t) => JSON.parse(t))).toEqual([{ type: "greet", hour: 9, place: "home", sound: true }]);
  });

  it("is never sent after voice was turned off again", async () => {
    const allow = stubBrowser();
    const client = new VoiceClient(handlers() as never);
    const started = client.start(null, "duplex");
    client.greet(9, "home");
    client.stop();
    allow();
    await started;
    FakeSocket.last?.ready();
    expect(FakeSocket.last?.sent ?? []).toEqual([]);
  });
});

describe("F58: Voice off always silences her", () => {
  it("pressed while the voice is still starting: no socket is opened, so nothing can be said", async () => {
    const allow = stubBrowser();
    const client = new VoiceClient(handlers() as never);
    const started = client.start(null, "duplex");
    client.stop(); // Voice off, then Voice off again (a double click)
    client.stop();
    allow();
    await started;
    expect(FakeSocket.last).toBeNull();
  });
});

describe("B4b (A9): the browser blocks sound before the first tap", () => {
  class BlockedContext extends FakeContext {
    state = "suspended";
    currentTime = 0;
    destination = {};
    resume() {
      this.state = "running";
      return Promise.resolve();
    }
    createBuffer() {
      return { duration: 0.1, copyToChannel: () => undefined };
    }
    createBufferSource() {
      return { connect: () => undefined, start: () => undefined, stop: () => undefined };
    }
  }

  async function opened() {
    const allow = stubBrowser();
    vi.stubGlobal("AudioContext", BlockedContext);
    const on = { ...handlers(), onOpening: vi.fn() };
    const client = new VoiceClient(on as never);
    const started = client.start(null, "duplex");
    allow();
    await started;
    const socket = FakeSocket.last;
    if (!socket) throw new Error("no socket opened");
    socket.ready();
    client.greet(9, "home");
    const sent = () => socket.sent.map((t) => JSON.parse(t) as Record<string, unknown>);
    const sound = () =>
      (socket.onmessage as unknown as (e: { data: ArrayBuffer }) => void)({ data: new Int16Array([1, 2]).buffer });
    return { client, on, socket, sent, sound };
  }
  const settle = () => new Promise((r) => setTimeout(r, 0));

  it("shows the line, asks for it again on the first tap only, and reports when it plays", async () => {
    window.location.hash = "#/";
    const { client, on, socket, sent, sound } = await opened();
    expect(sent()).toEqual([{ type: "greet", hour: 9, place: "home", sound: false }]);
    socket.onmessage?.({ data: JSON.stringify({ type: "opening", text: "Good morning." }) });
    expect(on.onOpening).toHaveBeenCalledWith("Good morning.");
    window.dispatchEvent(new Event("click"));
    await settle();
    window.dispatchEvent(new Event("click"));
    await settle();
    expect(sent().slice(1)).toEqual([{ type: "greet", hour: 9, place: "home", sound: true }]);
    sound();
    sound();
    expect(sent().slice(2)).toEqual([{ type: "opening_played" }]);
    client.stop();
  });

  it("stays quiet when the tap leaves Home", async () => {
    window.location.hash = "#/";
    const { client, sent } = await opened();
    window.location.hash = "#/boardroom";
    window.dispatchEvent(new Event("click"));
    await settle();
    expect(sent()).toHaveLength(1);
    window.location.hash = "#/";
    client.stop();
  });
});
