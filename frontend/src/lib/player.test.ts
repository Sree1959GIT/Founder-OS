import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { meetingQuiet, meetingSpeaks, playClip, playingKey, stopAll } from "@/lib/player";

/** F48: ONE audio player for the whole app. */

class FakeAudio {
  static all: FakeAudio[] = [];
  playing = false;
  src: string;
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(src: string) {
    this.src = src;
    FakeAudio.all.push(this);
  }
  play() {
    this.playing = true;
    return Promise.resolve();
  }
  pause() {
    this.playing = false;
  }
}

const heard = () => FakeAudio.all.filter((a) => a.playing);

/** A sample request that answers when told to, and notices when it is cancelled. */
function request() {
  let answer: (b: Blob) => void = () => undefined;
  let aborted = false;
  const load = (signal: AbortSignal) =>
    new Promise<Blob>((resolve, reject) => {
      answer = resolve;
      signal.addEventListener("abort", () => {
        aborted = true;
        reject(new DOMException("aborted", "AbortError"));
      });
    });
  return { load, answer: () => answer(new Blob(["x"])), aborted: () => aborted };
}

beforeEach(() => {
  FakeAudio.all = [];
  vi.stubGlobal("Audio", FakeAudio);
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
});
afterEach(() => {
  stopAll();
  vi.unstubAllGlobals();
});

describe("F48: one voice at a time", () => {
  it("a new Play stops the one playing", async () => {
    const a = request();
    const b = request();
    const first = playClip("sample:advisor:", a.load);
    a.answer();
    await first;
    expect(heard()).toHaveLength(1);
    const second = playClip("sample:market_scout:", b.load);
    expect(heard()).toHaveLength(0); // stopped at once, before the new one has even loaded
    b.answer();
    await second;
    expect(heard()).toHaveLength(1);
    expect(playingKey()).toBe("sample:market_scout:");
  });

  it("several quick Plays: the ones still loading are cancelled, only the last is heard", async () => {
    const [r0, r1, r2] = [request(), request(), request()];
    const plays = [r0, r1, r2].map((r, i) => playClip(`sample:agent${i}:`, r.load));
    expect(r0.aborted() && r1.aborted()).toBe(true);
    expect(r2.aborted()).toBe(false);
    r2.answer();
    expect(await Promise.all(plays)).toEqual([false, false, true]);
    expect(heard()).toHaveLength(1);
  });

  it("the same Play again stops it, also while it loads", async () => {
    const a = request();
    const first = playClip("sample:advisor:", a.load);
    expect(await playClip("sample:advisor:", request().load)).toBe(false);
    expect(a.aborted()).toBe(true);
    expect(await first).toBe(false);
    expect(playingKey()).toBeNull();
    const b = request();
    const again = playClip("sample:advisor:", b.load);
    b.answer();
    await again;
    expect(heard()).toHaveLength(1);
    await playClip("sample:advisor:", request().load);
    expect(heard()).toHaveLength(0);
  });

  it("meeting speech and samples never overlap", async () => {
    const hush = vi.fn();
    meetingSpeaks(hush);
    const a = request();
    const sample = playClip("sample:advisor:", a.load);
    expect(hush).toHaveBeenCalledTimes(1); // a sample silences the meeting
    a.answer();
    await sample;
    expect(heard()).toHaveLength(1);
    meetingSpeaks(hush); // the meeting speaks again: the sample stops
    expect(heard()).toHaveLength(0);
    expect(playingKey()).toBe("meeting");
    meetingQuiet();
    expect(playingKey()).toBeNull();
  });
});
