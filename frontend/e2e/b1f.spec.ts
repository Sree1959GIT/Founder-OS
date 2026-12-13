import { expect, test, type Page } from "@playwright/test";

// B1f (founder cloud test 13 Dec on 23ab193, Groq). Items 1-2 through the real frontend, the real backend and its
// real voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice). A slow agent and an agent whose own
// call fails are set with the dev control `dev_agent` (fake models only), as throttled Groq and its 429 were. The
// owner's words go over the voice socket, as when spoken; what is said is read from the socket ("say", "dropped") and
// from the page (the caption).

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


const HOLDS = /^(Let me look at that|One moment|Just a moment|Bear with me|Still working on it)/;
const answerBy = (agent: string) => (l: Line) => l.speaker === agent && !HOLDS.test(l.text) && l.text.split(" ").length > 3;

type Dropped = { run_id: string; agent: string; why: string };

/** The backend's "dropped" notices: an agent's answer to the owner that was not said, and why. */
async function drops(wire: Wire): Promise<Dropped[]> {
  const raw = await wire.page.evaluate(() => window.__voiceIn ?? []);
  return raw
    .filter((m) => m.includes('"dropped"'))
    .map((m) => JSON.parse(m) as Dropped & { type?: string })
    .filter((m) => m.type === "dropped");
}

/** Drops the owner did not cause: a run she replaced (an utterance cut short), stopped or closed is hers. */
async function dropped(wire: Wire): Promise<Dropped[]> {
  return (await drops(wire)).filter((d) => !["superseded", "stopped", "closed"].includes(d.why));
}

/** The run ids of the lines said ("say"), with their speaker. */
async function saidRuns(wire: Wire): Promise<{ run_id?: string | null; speaker?: string | null; text?: string }[]> {
  const raw = await wire.page.evaluate(() => window.__voiceIn ?? []);
  return raw
    .filter((m) => m.includes('"say"'))
    .map((m) => JSON.parse(m) as { type?: string; run_id?: string | null; speaker?: string | null; text?: string })
    .filter((m) => m.type === "say");
}

async function atTheTable(wire: Wire) {
  await meeting(wire);
  await heard(wire, has("Do you agree with the findings"), 0, 90_000);
  await wire.page.waitForTimeout(1500);
}

test("B1f item 1: a slow Prioritiser keeps the floor and answers (the app's own floor reset never drops it)", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await say(wire, "I want to get Prioritiser.");
  await heard(wire, has("the Prioritiser, has joined.")); // B2 A1: the Advisor's hand-in, no line of her own
  await page.waitForTimeout(1000);
  // throttled Groq, then Gemini: slower than the 8 s a hand-over waits before the agenda resumes
  await send(wire, { type: "dev_agent", agent: "prioritiser", delay_s: 10 });
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "What should be our priority now?");
  const answer = await heard(wire, answerBy("prioritiser"), mark, 45_000);
  await expect(page.getByTestId("caption-bar")).toContainText("Prioritiser", { timeout: 15_000 });
  expect(answer.text).not.toMatch(/^My view:/);
  expect(await dropped(wire)).toEqual([]);
});

test("B1f item 1: an agent whose own call fails still answers in its own voice, never the Advisor in its place", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await send(wire, { type: "dev_agent", agent: "financial_analyst", fail: true });
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "Financial Analyst, do you think we have that kind of money to spend?");
  await heard(wire, answerBy("financial_analyst"), mark, 45_000);
  await read(wire);
  expect(wire.lines.slice(mark).filter((l) => l.speaker === "advisor" && l.text.startsWith("Let's stay focused"))).toEqual([]);
  expect(await dropped(wire)).toEqual([]);
});

test("B1f item 1 (guard): the owner taps the Advisor while the agent's answer is coming: it is not said", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await send(wire, { type: "dev_agent", agent: "devils_advocate", delay_s: 6 });
  await say(wire, "Devil's Advocate, what worries you most?");
  await page.waitForTimeout(1500);
  await send(wire, { type: "talk_to", agent: "advisor" }); // the owner moved on: a tap on her face
  await expect.poll(async () => (await drops(wire)).filter((d) => d.agent === "devils_advocate").length, { timeout: 30_000 }).toBeGreaterThan(0);
  const gone = (await drops(wire)).filter((d) => d.agent === "devils_advocate");
  expect(gone.map((d) => d.why)).toEqual(["moved_on"]);
  // that answer is never said (her agenda may still call on him for the round: a line of another run)
  expect((await saidRuns(wire)).filter((m) => m.run_id === gone[0]?.run_id)).toEqual([]);
});

test("B1f item 2: a question cut into three utterances is asked whole and answered by the agent named, from the options", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  // his own call fails (Groq's 429): his answer comes from the record's options, as asked
  await send(wire, { type: "dev_agent", agent: "financial_analyst", delay_s: 2, fail: true });
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "Financial Analyst, do you think we have that kind of money to spend?");
  await page.waitForTimeout(400);
  await say(wire, "to appoint a remote rep in Dubai?");
  await page.waitForTimeout(400);
  await say(wire, "in January, 2027?");
  const answer = await heard(wire, answerBy("financial_analyst"), mark, 45_000);
  expect(answer.text).toContain("remote rep");
  expect(answer.text).toContain("January 2027");
  await page.waitForTimeout(2000);
  await read(wire);
  const hers = wire.lines.slice(mark).filter((l) => l.speaker === "advisor");
  expect(hers.filter((l) => l.text.startsWith("Let's stay focused"))).toEqual([]);
  expect(await dropped(wire)).toEqual([]);
});
