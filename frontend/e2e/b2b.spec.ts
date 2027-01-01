import { expect, test, type Page } from "@playwright/test";
import { answeredBy, HOLDS } from "./holds";

// B2b (founder cloud test 14 Dec, Groq): the founder's exact lines through the real frontend, the real backend and its
// voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice). Item 1: a hand from George's own findings
// (no dev control); item 2: a straight answer to a yes/no question; item 3: "That's okay" starts the team and the
// Advisor opens while it works (a slow team: the dev control `dev_team`, fake models only); item 4: the add phrasings.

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


const VERDICT = /^(yes|yeah|no|not |only if|only just|we can|we can't|we cannot|we do|we don't|we have|it depends)/i;

test("B2b item 4: 'Can we get People & Ops in the meeting, Neera?' and 'I want to get People & Ops into the boardroom.' bring her in", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await read(wire);
  let mark = wire.lines.length;
  await say(wire, "Can we get People & Ops in the meeting, Neera?");
  await heard(wire, has("People & Ops, has joined."), mark, 45_000);
  await expect(seat(page, "people_ops")).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(1500);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "I want to get People & Ops into the boardroom.");
  await heard(wire, (l) => l.speaker === "advisor" || l.speaker === "people_ops", mark, 30_000);
  await page.waitForTimeout(1500);
  await read(wire);
  const all = wire.lines.map((l) => l.text);
  expect(all.filter((t) => /not quite with you|^Fair enough\. Sorry/.test(t))).toEqual([]);
  await expect(seat(page, "people_ops")).toBeVisible();
});

test("B2b item 2: 'George, do we have enough money …?' is answered with a verdict first and the runway figures", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await say(wire, "I want to get Prioritiser.");
  await heard(wire, has("the Prioritiser, has joined."), 0, 45_000);
  await read(wire);
  let mark = wire.lines.length;
  await say(wire, "What should be our priority now?");
  await heard(wire, answerBy("prioritiser"), mark, 45_000);
  await page.waitForTimeout(3000);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "George, do we have enough money to start Dubai office or whatever Prioritiser mentioned now?");
  const george = await heard(wire, answerBy("financial_analyst"), mark, 45_000);
  expect(george.text).toMatch(VERDICT);
  expect(george.text).toContain("runway");
  expect(george.text).not.toContain("October 2026");
  await expect(page.getByTestId("caption-bar")).toContainText(george.text.split(":")[0] ?? george.text, { timeout: 30_000 });
});

test("B2b item 3: 'That's okay' starts the team; the Advisor opens right after the introductions while it works", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await send(wire, { type: "dev_team", delay_s: 8 });
  await say(wire, "Should we open a Dubai office?");
  await heard(wire, has("Want a deeper look?"));
  await say(wire, "Yes");
  await heard(wire, has("Anyone else, or fewer?"));
  await say(wire, "That's okay");
  await expect(wire.page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  const opening = await heard(wire, has("Let's hear from each of you."), 0, 30_000);
  expect(opening.speaker).toBe("advisor");
  await read(wire);
  // the team is still working: no finding yet when she opens
  expect(wire.lines.some((l) => l.text.endsWith("what do we know?"))).toBe(false);
  await expect(page.getByTestId("caption-bar")).toContainText("Let's hear from each of you.", { timeout: 30_000 });
  await heard(wire, has("what do we know?"), 0, 60_000);
  await read(wire);
  expect(wire.lines.filter((l) => l.text.endsWith("Let's hear from each of you.")).length).toBe(1);
  expect(wire.lines.filter((l) => /not quite with you/.test(l.text))).toEqual([]);
  await send(wire, { type: "dev_team", delay_s: 0 });
});

// B4-fix6 D2 (founder decision, 1 Jan evening): the one he asks by name answers; when it has finished, she gives the
// floor to the raised hand herself, answers its point, and the floor is his again.
test("B2b item 1: George raises a hand from his own findings after another agent's answer, and she gives him the floor", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await read(wire);
  const point = "Nobody owns the budget yet, so nobody can confirm the spending stays inside the plan.";
  expect(wire.lines.some((l) => l.text === point)).toBe(false); // never said in the findings round
  const mark = wire.lines.length;
  await say(wire, "Victor, what should we confirm first?");
  await expect(seat(page, "financial_analyst").getByTestId("raised-hand")).toBeVisible({ timeout: 45_000 });
  const said = await heard(wire, (l) => l.text === point, mark, 45_000);
  expect(said.speaker).toBe("financial_analyst");
  await heard(wire, (l) => l.speaker === "advisor" && l.text.includes("Back to you"), mark, 30_000);
  const lines = wire.lines.slice(mark);
  const victor = lines.findIndex(answeredBy("devils_advocate"));
  const given = lines.findIndex((l) => l.speaker === "advisor" && l.text.startsWith("George, your hand is up."));
  expect(victor).toBeGreaterThanOrEqual(0);
  expect(given).toBeGreaterThan(victor); // never before Victor has answered
  expect(lines.findIndex((l) => l.speaker === "financial_analyst")).toBe(given + 1); // and only when she says so
  await expect(seat(page, "financial_analyst").getByTestId("raised-hand")).toHaveCount(0, { timeout: 15_000 });
});

// B2b-fix (founder Windows test 14 Dec 15:01-15:15 IST, cloud Groq, on 5479f5f). Victor's findings are a risk card
// (tests/e2e_app.py DA_CARD); George's answer on contractors makes Victor raise a hand.
const LABEL = /\b(Risk|Likelihood|Impact|Mitigation)\s*:/;

test("B2b-fix item 3: 'Yes, let's continue.' with Victor's hand up gives Victor the floor, not George", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await send(wire, { type: "dev_hand_pause", seconds: 120 }); // no quiet pause gives the hand: only the owner's words
  await read(wire);
  let mark = wire.lines.length;
  await say(wire, "George, what will the contractors in Dubai cost us?");
  await heard(wire, answerBy("financial_analyst"), mark, 45_000);
  await expect(seat(page, "devils_advocate").getByTestId("raised-hand")).toBeVisible({ timeout: 45_000 });
  await page.waitForTimeout(2500);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Yes, let's continue.");
  const given = await heard(wire, (l) => l.text.startsWith("Victor, your hand is up."), mark, 30_000);
  expect(given.speaker).toBe("advisor");
  const point = await heard(wire, (l) => l.speaker === "devils_advocate", mark, 30_000);
  expect(point.text).not.toMatch(LABEL);
  await page.waitForTimeout(1500);
  await read(wire);
  expect(wire.lines.slice(mark).filter((l) => l.speaker === "financial_analyst")).toEqual([]); // George never goes on
  await expect(seat(page, "devils_advocate").getByTestId("raised-hand")).toHaveCount(0, { timeout: 15_000 });
  await send(wire, { type: "dev_hand_pause", seconds: 1.2 });
});

test("B2b-fix item 4: Victor's raised hand says a sentence from his risk card, never 'Mitigation: …'", async ({ page }) => {
  test.setTimeout(180_000);
  const wire = await voiceOn(page);
  await atTheTable(wire);
  await agendaHeard(wire);
  await read(wire);
  const mark = wire.lines.length;
  await say(wire, "George, what will the contractors in Dubai cost us?");
  await expect(seat(page, "devils_advocate").getByTestId("raised-hand")).toBeVisible({ timeout: 45_000 });
  // his sentence on the screen: watched from now on, since her answer to it takes its place as soon as he has said it
  const shown = page.waitForFunction(
    () => document.querySelector('[data-testid="caption-bar"]')?.textContent?.includes("Contractor costs in Dubai"),
    undefined,
    { timeout: 80_000 },
  );
  // B4-fix6 D2 (founder decision): when George has finished she gives Victor the floor, with no word of his
  await heard(wire, (l) => l.text.startsWith("Victor, your hand is up."), mark, 45_000);
  const point = await heard(wire, (l) => l.speaker === "devils_advocate", mark, 30_000);
  expect(point.text).toBe("Contractor costs in Dubai could rise well above the plan.");
  await shown;
  await read(wire);
  expect(wire.lines.filter((l) => LABEL.test(l.text))).toEqual([]);
});
