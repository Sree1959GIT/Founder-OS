import { expect, test, type Page } from "@playwright/test";
import { HOLDS, answeredBy } from "./holds";

// B2 (founder cloud test 13 Dec, Groq): A1 (one synchronised hand-in), A2 (no holding line for a question to a named
// agent: the seat shows "thinking…") and Part B (raised hands ✋) through the real frontend, the real backend and its
// voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice). A slow agent and a forced disagreement are
// set with the dev control `dev_agent` (fake models only).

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

async function atTheTable(wire: Wire) {
  await meeting(wire);
  await heard(wire, has("Do you agree with the findings"), 0, 90_000);
  await wire.page.waitForTimeout(1500);
}

const seat = (page: Page, agent: string) => page.getByTestId("boardroom-table").locator(`[data-testid="seat"][data-type="${agent}"]`);

/** The agenda heard in the browser (its last line on the caption), so the owner's next words come after it, as the
 * founder's do: a turn spoken over lines still playing holds them and they are said after it (§11.42). */
async function agendaHeard(wire: Wire) {
  await expect(wire.page.getByTestId("caption-bar")).toContainText("Do you agree with the findings", { timeout: 60_000 });
  await wire.page.waitForTimeout(1500);
}

test("B2 A1: 'Speak to Prioritiser.' is one hand-in: joining, then '<Name>, the Prioritiser, has joined.', then its answer", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await say(wire, "What should be our priority now?");
  await page.waitForTimeout(1500);
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "Speak to Prioritiser.");
  const joined = await heard(wire, has("the Prioritiser, has joined."), mark, 45_000);
  expect(joined.speaker).toBe("advisor");
  await heard(wire, answerBy("prioritiser"), mark, 45_000);
  await expect(seat(page, "prioritiser")).toBeVisible({ timeout: 15_000 });
  // Part C: the founder's names on the seats (by name or role)
  await expect(seat(page, "prioritiser").getByTestId("seat-first")).toHaveText("Sarah");
  await expect(seat(page, "financial_analyst").getByTestId("seat-first")).toHaveText("George");
  const said = wire.lines.slice(mark);
  expect(said.filter((l) => /isn't at the table|bring them in/.test(l.text))).toEqual([]);
  const joining = said.findIndex((l) => l.text === "The Prioritiser is joining us.");
  const at = said.findIndex((l) => l.text === joined.text);
  const answer = said.findIndex(answerBy("prioritiser"));
  expect(joining).toBeGreaterThanOrEqual(0);
  expect(joining < at && at < answer).toBe(true);
  expect(await dropped(wire)).toEqual([]);
});

// B4-fix3 F27 changed the rule of 13 Dec on purpose: every wait gets one line, and the agent asked says it itself.
test("B2 A2: a slow named agent says its own one holding line, never the Advisor; its seat shows 'thinking…'", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await say(wire, "I want to get Prioritiser.");
  await heard(wire, has("the Prioritiser, has joined."), 0, 45_000);
  await page.waitForTimeout(1000);
  await send(wire, { type: "dev_agent", agent: "prioritiser", delay_s: 6 });
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "Prioritiser, what should be our priority now?");
  await expect(seat(page, "prioritiser").getByTestId("seat-status")).toHaveText(/thinking/, { timeout: 15_000 });
  await heard(wire, answerBy("prioritiser"), mark, 45_000);
  expect(wire.lines.slice(mark).filter((l) => HOLDS.test(l.text)).map((l) => l.speaker)).toEqual(["prioritiser"]);
  await expect(seat(page, "prioritiser").getByTestId("seat-status")).toHaveCount(0, { timeout: 15_000 });
});

test("B2 Part B: an agent with a point raises a hand (✋ on its seat); the Advisor gives it the floor at the pause", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await say(wire, "I want to speak to the Financial Analyst.");
  await heard(wire, answeredBy("financial_analyst"), 0, 45_000);
  await page.waitForTimeout(1000);
  const point = "I disagree: the payback assumes every office fills in its first quarter.";
  // the Financial Analyst slow enough for the hand to be seen before the Advisor gives it the floor
  await send(wire, { type: "dev_agent", agent: "devils_advocate", disagree: point });
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "What is our runway?");
  await expect(seat(page, "devils_advocate").getByTestId("raised-hand")).toBeVisible({ timeout: 45_000 });
  const given = await heard(wire, has("your hand is up"), mark, 45_000);
  expect(given.speaker).toBe("advisor");
  const said = await heard(wire, (l) => l.text === point, mark, 30_000);
  expect(said.speaker).toBe("devils_advocate");
  const lines = wire.lines.slice(mark);
  expect(lines.findIndex((l) => l.speaker === "financial_analyst")).toBeLessThan(lines.findIndex((l) => l.text === given.text));
  await expect(seat(page, "devils_advocate").getByTestId("raised-hand")).toHaveCount(0, { timeout: 15_000 });
});
