import { expect, test, type Page } from "@playwright/test";
import { answeredBy } from "./holds";

// B1e (founder voice test 12 Dec on 65ddfa6, local and cloud: the same failures on both). Items 1-3 through the real
// frontend, the real backend and its real voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice).
// The owner's words go over the voice socket, as when spoken; what she says is read from the socket ("say") and from
// the page: the caption shown and the audio queued in the browser (AudioBufferSourceNode.start).

test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
    ...(process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {}),
  },
});

type Line = { speaker: string; text: string };
type Wire = { page: Page; lines: Line[]; log: string[] };

declare global {
  interface Window {
    __voice?: WebSocket;
    __voiceIn?: string[];
    __played?: number;
    __suspended?: boolean;
  }
}

async function voiceOn(page: Page): Promise<Wire> {
  await page.addInitScript(() => {
    const Native = window.WebSocket;
    window.__voiceIn = [];
    window.__played = 0;
    window.__suspended = false;
    class Recorded extends Native {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols);
        if (String(url).includes("/ws/voice")) {
          window.__voice = this;
          this.addEventListener("message", (e: MessageEvent) => {
            if (typeof e.data === "string") window.__voiceIn?.push(e.data);
          });
        }
      }
    }
    window.WebSocket = Recorded as typeof WebSocket;
    // Audio queued for speech in the browser, and whether the voice's audio is held (suspended) or playing.
    const start = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args: Parameters<typeof start>) {
      window.__played = (window.__played ?? 0) + 1;
      return start.apply(this, args);
    };
    const suspend = AudioContext.prototype.suspend;
    AudioContext.prototype.suspend = function () {
      window.__suspended = true;
      return suspend.call(this);
    };
    const resume = AudioContext.prototype.resume;
    AudioContext.prototype.resume = function () {
      window.__suspended = false;
      return resume.call(this);
    };
  });
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  await page.goto("/");
  await page.getByTestId("welcome").getByRole("button", { name: "Talk", exact: true }).click();
  const wire: Wire = { page, lines: [], log: [] };
  await expect.poll(() => read(wire).then(() => wire.log.some((m) => m.includes('"ready"'))), { timeout: 15_000 }).toBe(true);
  return wire;
}

async function read(wire: Wire) {
  const raw = await wire.page.evaluate(() => window.__voiceIn ?? []);
  wire.log = raw.filter((m) => !m.includes('"metrics"')).map((m) => m.slice(0, 200));
  wire.lines = [];
  for (const m of raw) {
    try {
      const msg = JSON.parse(m) as { type?: string; text?: string; speaker?: string | null };
      if (msg.type === "say" && msg.text) wire.lines.push({ speaker: msg.speaker ?? "advisor", text: msg.text });
    } catch {
      // not JSON
    }
  }
}

async function send(wire: Wire, message: Record<string, unknown>) {
  await wire.page.evaluate((m) => window.__voice?.send(JSON.stringify(m)), message);
}

/** The owner's words over the voice socket, as the recogniser would send them. */
async function say(wire: Wire, text: string) {
  await send(wire, { type: "text", text });
}

async function heard(wire: Wire, match: (l: Line) => boolean, from = 0, timeout = 30_000): Promise<Line> {
  let found: Line | undefined;
  await expect
    .poll(async () => {
      await read(wire);
      found = wire.lines.slice(from).find(match);
      return Boolean(found);
    }, { timeout })
    .toBe(true)
    .catch((e) => {
      throw new Error(`${String(e)}\n${wire.log.slice(-40).join("\n")}`);
    });
  return found as Line;
}

const has = (part: string) => (l: Line) => l.text.includes(part);

async function meeting(wire: Wire) {
  await say(wire, "Should we open a Dubai office?");
  await heard(wire, has("Want a deeper look?"));
  await say(wire, "Yes");
  await heard(wire, has("Anyone else, or fewer?"));
  await say(wire, "That's fine");
  await expect(wire.page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
}

async function played(page: Page): Promise<number> {
  return page.evaluate(() => window.__played ?? 0);
}

test("B1e item 1: a named agent asked at the table answers there: shown and queued for speech, never a hand-over", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await meeting(wire);
  await heard(wire, has("Do you agree with the findings"), 0, 90_000);
  await page.waitForTimeout(1500);
  await read(wire);
  const mark = wire.lines.length;
  const before = await played(page);
  await say(wire, "Financial Analyst, do you think we can spend that kind of money?");
  const answer = await heard(wire, answeredBy("financial_analyst"), mark);
  await read(wire);
  expect(wire.lines.slice(mark).map((l) => l.text)).not.toContain("Sure, I'll hand over to the Financial Analyst.");
  expect(answer.text).not.toMatch(/^(Mm, good\. )?Financial Analyst here/);
  // Shown: the caption names him while his line is said. Queued for speech: the browser queued audio for it, and
  // the voice is not held.
  await expect(page.getByTestId("caption-bar")).toContainText("Financial Analyst", { timeout: 15_000 });
  await expect.poll(() => played(page), { timeout: 15_000 }).toBeGreaterThan(before);
  expect(await page.evaluate(() => window.__suspended)).toBe(false);
});

test("B1e item 2: the spend check-in, then Continue: the waiting agent's answer arrives", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await meeting(wire);
  await heard(wire, has("Do you agree with the findings"), 0, 90_000);
  await say(wire, "Devil's Advocate, what worries you most?");
  await heard(wire, answeredBy("devils_advocate"), 0, 30_000);
  await page.waitForTimeout(1500);
  // The meeting's spend check-in comes now; the fake model's calls wait at its gate, as cloud calls do.
  await send(wire, { type: "dev_cost_check" });
  await heard(wire, has("Shall I continue?"));
  // Heard to its end first: spoken over in the same moment it is asked once, not twice (B4-fix1 F12, test_b4_fix1.py).
  // B4-fix6 D2: a raised hand may be speaking before her question, so the end is the voice falling silent, not a time.
  await expect
    .poll(async () => {
      await read(wire);
      const states = wire.log.map((m, i) => (m.includes('"type": "state"') ? i : -1)).filter((i) => i >= 0);
      const last = states[states.length - 1] ?? -1;
      const asked = wire.log.map((m) => m.includes("Shall I continue?")).lastIndexOf(true);
      return last > asked && (wire.log[last] ?? "").includes('"idle"');
    }, { timeout: 15_000 })
    .toBe(true)
    .catch((e) => {
      throw new Error(`${String(e)}\n${wire.log.slice(-40).join("\n")}`);
    });
  await read(wire);
  let mark = wire.lines.length;
  await say(wire, "Devil's Advocate, are you okay with our priorities?");
  await heard(wire, has("Shall I continue?"), mark); // never silence: her question again, the team waits
  await expect(page.getByTestId("continue-spend")).toBeVisible({ timeout: 10_000 });
  await read(wire);
  mark = wire.lines.length;
  await page.getByTestId("continue-spend").click();
  await heard(wire, has("Okay, carrying on."), mark);
  const answer = await heard(wire, answeredBy("devils_advocate"), mark, 30_000);
  expect(answer.text).not.toMatch(/Shall I continue\?/);
  // and the meeting goes on: the next question is answered too
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Is the answer ready?");
  await heard(wire, (l) => l.speaker === "devils_advocate" || (l.speaker === "advisor" && !l.text.includes("Shall I continue?")), mark, 30_000);
  await read(wire);
  expect(wire.lines.slice(mark).some((l) => l.text.includes("Shall I continue?"))).toBe(false);
});

test("B1e item 3: Mute turns off only the founder's mic: the team's lines still play", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await meeting(wire);
  // Hands-free listening on the backend; the browser's own mic stays quiet (push-to-talk on screen), so the only
  // sound the backend hears is the test's.
  await send(wire, { type: "mode", mode: "duplex" });
  // While the findings are said, a sound starts (the owner, or the room): the voice holds for it ...
  const tone = await page.evaluate(() => {
    const samples = new Int16Array(16000 * 0.3);
    for (let i = 0; i < samples.length; i++) samples[i] = Math.round(0.3 * 32767 * Math.sin(i / 5));
    return Array.from(new Uint8Array(samples.buffer));
  });
  await expect
    .poll(async () => {
      await page.evaluate((bytes) => {
        const data = new Uint8Array(bytes);
        for (let i = 0; i < data.length; i += 1024) window.__voice?.send(data.slice(i, i + 1024));
      }, tone);
      await page.waitForTimeout(300);
      await read(wire);
      return wire.log.some((m) => m.includes('"type": "pause"') || m.includes('"type":"pause"'));
    }, { timeout: 60_000, intervals: [500] })
    .toBe(true);
  expect(await page.evaluate(() => window.__suspended)).toBe(true);
  // ... and the founder presses Mute before saying anything. Only the mic goes off: the voice plays on.
  const beforeMute = await page.evaluate(() => (window.__voiceIn ?? []).length);
  await page.getByRole("button", { name: /^Mute$/ }).click();
  await expect(page.getByRole("button", { name: /^Muted$/ })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__suspended), { timeout: 5_000 }).toBe(false);
  // The backend played on (it sent "resume"), and the browser's audio runs: the team's queued and later lines are
  // heard while muted. (65ddfa6: no resume, the audio stayed suspended until unmute.)
  await expect
    .poll(async () => {
      const raw = await page.evaluate(() => window.__voiceIn ?? []);
      return raw.slice(beforeMute).some((m) => m.includes('"type": "resume"') || m.includes('"type":"resume"'));
    }, { timeout: 10_000 })
    .toBe(true);
  expect(await page.evaluate(() => window.__played ?? 0)).toBeGreaterThan(0);
  expect(await page.evaluate(() => window.__suspended)).toBe(false);
  // Unmuted, the mic is the founder's again.
  await page.getByRole("button", { name: /^Muted$/ }).click();
  await expect(page.getByRole("button", { name: /^Mute$/ })).toBeVisible();
});
