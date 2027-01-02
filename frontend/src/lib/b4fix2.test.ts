import { readFileSync } from "node:fs";

import { beforeEach, describe, expect, it } from "vitest";

import { applyLite, liteOn, noteLocalModel } from "@/lib/lite";

/** B4-fix2 (the founder's re-test, 29-30 Dec). Fakes only. */

const fast = { reducedMotion: false, cores: 16, memoryGb: 8 };

describe("F17: Lite mode turns on by itself while the chat model runs on this PC", () => {
  beforeEach(() => window.localStorage.clear());

  it("Automatic follows the model; the member's own choice wins", () => {
    expect(liteOn("auto", { ...fast, localModel: true })).toBe(true);
    expect(liteOn("auto", { ...fast, localModel: false })).toBe(false);
    expect(liteOn("off", { ...fast, localModel: true })).toBe(false);
  });

  it("is on before the first paint of the next visit, and goes when the model is elsewhere", () => {
    noteLocalModel(true);
    expect(document.documentElement.dataset.lite).toBe("1");
    delete document.documentElement.dataset.lite;
    expect(applyLite()).toBe(true); // a new page, before the backend has answered
    noteLocalModel(false);
    expect(document.documentElement.dataset.lite).toBeUndefined();
  });

  it("the speaking face has a still glow, whatever the look", () => {
    const css = readFileSync("src/index.css", "utf-8");
    const frames = [...css.matchAll(/@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g)].map((m) => m[0]);
    expect(frames.length).toBeGreaterThan(0);
    for (const f of frames) expect(f).not.toMatch(/box-shadow|filter/);
    const speaking = css.match(/\n\.face-speaking \{[^}]*\}/)?.[0] ?? "";
    expect(speaking).toContain("box-shadow");
    expect(speaking).not.toContain("animation");
  });
});
