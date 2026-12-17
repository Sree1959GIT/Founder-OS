import { expect, test, type Page } from "@playwright/test";

// B3-fix4 (founder's live test 17 Dec, run.bat, Chrome): through the real frontend, the real backend and its voice
// socket (tests/e2e_app.py: scripted model, fake recogniser and voice). Each test fails on e4cf268.
// B1 one click opens a thread once ("Opening…"); B2 "Yes, let's start there." after a click on Home goes to the open
// item's owner (with none, two or three points to choose from); B3 opening a thread keeps its date; B4 a second thread on the topic has its own title; B5 the greeting
// is said once, on Home only; B6 tapping Meera's face turns hands-free on and off, visibly.

test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
    ...(process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {}),
  },
});

type Line = { speaker: string; text: string; page: string };
type Wire = { page: Page; lines: Line[]; sent: string[]; log: string[] };
type ThreadRow = { id: string; title: string; status: string; line: string; updated: string; open_items: string[] };

declare global {
  interface Window {
    __voice?: WebSocket;
    __voiceIn?: string[];
    __voiceOut?: string[];
  }
}

/** Every voice message in and out, each with the page's address when it came (B5: where a line was said). */
async function recorded(page: Page) {
  await page.addInitScript(() => {
    const Native = window.WebSocket;
    window.__voiceIn = [];
    window.__voiceOut = [];
    class Recorded extends Native {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols);
        if (String(url).includes("/ws/voice")) {
          window.__voice = this;
          this.addEventListener("message", (e: MessageEvent) => {
            if (typeof e.data === "string") window.__voiceIn?.push(`${window.location.hash}\u0000${e.data}`);
          });
          const send = this.send.bind(this);
          this.send = (data: string | ArrayBufferLike | Blob | ArrayBufferView) => {
            if (typeof data === "string") window.__voiceOut?.push(data);
            send(data);
          };
        }
      }
    }
    window.WebSocket = Recorded as typeof WebSocket;
  });
}

async function read(wire: Wire) {
  const raw = await wire.page.evaluate(() => window.__voiceIn ?? []);
  wire.sent = await wire.page.evaluate(() => window.__voiceOut ?? []);
  wire.log = raw.filter((m) => !m.includes('"metrics"')).map((m) => m.slice(0, 220));
  wire.lines = [];
  for (const m of raw) {
    const [where = "", body = ""] = m.split("\u0000");
    try {
      const msg = JSON.parse(body) as { type?: string; text?: string; speaker?: string | null };
      if (msg.type === "say" && msg.text) wire.lines.push({ speaker: msg.speaker ?? "advisor", text: msg.text, page: where });
    } catch {
      // not JSON
    }
  }
}

function wireOf(page: Page): Wire {
  return { page, lines: [], sent: [], log: [] };
}

async function ready(wire: Wire) {
  await expect.poll(() => read(wire).then(() => wire.log.some((m) => m.includes('"ready"'))), { timeout: 15_000 }).toBe(true);
}

async function talk(page: Page): Promise<Wire> {
  await page.getByTestId("welcome").getByRole("button", { name: "Talk", exact: true }).click();
  const wire = wireOf(page);
  await ready(wire);
  return wire;
}

async function send(wire: Wire, message: Record<string, unknown>) {
  await wire.page.evaluate((m) => window.__voice?.send(JSON.stringify(m)), message);
}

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
      throw new Error(`${String(e)}\n${wire.log.slice(-40).join("\n")}\nSENT ${wire.sent.slice(-12).join("\n")}`);
    });
  return found as Line;
}

async function settle(wire: Wire, ms = 1200): Promise<number> {
  await wire.page.waitForTimeout(ms);
  await read(wire);
  return wire.lines.length;
}

async function threads(page: Page): Promise<ThreadRow[]> {
  const res = await page.request.get("/api/threads");
  return ((await res.json()) as { threads: ThreadRow[] }).threads;
}

const has = (part: string) => (l: Line) => l.text.includes(part);
const GREETING = /^(?:Good (?:morning|afternoon|evening|night)\b|What should I call you\?)/;
const ACCOUNTING = "Should we switch our accounting software?";

/** A decision discussed, its findings given and the meeting kept open (the thread Home offers to continue). */
async function keptAccounting(page: Page, wire: Wire, question = ACCOUNTING) {
  let mark = await settle(wire, 300);
  await say(wire, question);
  await heard(wire, (l) => /deeper look\?|Pick that up, or is this new\?/.test(l.text), mark);
  await read(wire);
  if (wire.lines.slice(mark).some((l) => l.text.includes("Pick that up, or is this new?"))) {
    mark = wire.lines.length;
    await say(wire, "It's new.");
    await heard(wire, (l) => /deeper look\?|Anyone else, or fewer\?/.test(l.text), mark);
  }
  await read(wire);
  if (!wire.lines.slice(mark).some((l) => l.text.includes("Anyone else, or fewer?"))) {
    mark = wire.lines.length;
    await say(wire, "Yes");
    await heard(wire, has("Anyone else, or fewer?"), mark);
  }
  mark = await settle(wire, 300);
  await say(wire, "That's fine");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await heard(wire, has("Do you agree with the findings"), mark, 90_000);
  mark = await settle(wire, 1500);
  await say(wire, "Close the meeting");
  await heard(wire, has("keep this open for later?"), mark, 60_000);
  mark = await settle(wire, 1000);
  await say(wire, "Keep it open");
  await heard(wire, has("Thank you, everyone."), mark, 60_000);
  await settle(wire, 500);
}

test.beforeEach(async ({ page }) => {
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  expect((await page.request.put("/api/profile", { data: { first_name: "Sreedhar" } })).ok()).toBe(true);
});

test("B5: the greeting is said once per app start, on Home only (never in the boardroom or on Settings)", async ({ page }) => {
  test.setTimeout(90_000);
  await recorded(page);
  // voice turned on in the boardroom, by her face
  await page.goto("/#/boardroom");
  await page.getByTestId("seat-face").first().click();
  const wire = wireOf(page);
  await ready(wire);
  // the test browser's fake microphone hums like speech, which holds her lines back hands-free: hold to talk
  await send(wire, { type: "mode", mode: "ptt" });
  await send(wire, { type: "dev_new_app" }); // fake models only: the greeting as at an app start
  await page.waitForTimeout(800);
  await page.goto("/#/settings");
  await page.waitForTimeout(2500);
  await page.goto("/#/boardroom");
  await page.waitForTimeout(1500);
  await page.goto("/#/settings");
  await page.waitForTimeout(2500);
  await read(wire);
  expect(wire.lines.filter((l) => GREETING.test(l.text)), "a greeting said off Home").toEqual([]);
  expect(wire.sent.filter((m) => m.includes('"greet"') && m.includes('"home"')), "a Home greeting asked for off Home").toEqual([]);
  // Home: said there, once
  await page.goto("/#/");
  await heard(wire, (l) => GREETING.test(l.text), 0, 15_000);
  await page.goto("/#/settings");
  await page.waitForTimeout(1500);
  await page.goto("/#/");
  await page.waitForTimeout(2500);
  await read(wire);
  const greetings = wire.lines.filter((l) => GREETING.test(l.text));
  expect(greetings.length).toBe(1);
  expect(greetings[0]?.page).toMatch(/^#\/?$/);
});

test("B6: tapping Meera's face turns hands-free on with a visible Listening, and the same face turns it off", async ({ page }) => {
  test.setTimeout(90_000);
  await recorded(page);
  await page.goto("/");
  const face = page.getByTestId("welcome").getByRole("button", { name: /Talk to |Stop listening hands-free/ }).first();
  await face.click(); // voice off: the tap turns voice on, hands-free
  const wire = wireOf(page);
  await ready(wire);
  const mode = page.getByTestId("welcome").getByTestId("voice-mode");
  await expect(mode).toHaveText("Listening", { timeout: 10_000 });
  await expect(face).toHaveAttribute("aria-pressed", "true");
  await face.click();
  await expect(mode).toHaveText("Hold to talk", { timeout: 10_000 });
  await expect(face).toHaveAttribute("aria-pressed", "false");
  await read(wire);
  expect(wire.sent.filter((m) => m.includes('"mode"')).at(-1)).toContain('"ptt"');
  await face.click();
  await expect(mode).toHaveText("Listening", { timeout: 10_000 });

  // the boardroom: her face does the same, and the bar says it
  await page.goto("/#/boardroom");
  const bar = page.getByTestId("voice-mode").last();
  await expect(bar).toHaveText(/Listening/, { timeout: 10_000 });
  const seat = page.locator('[data-testid="seat"][data-type="advisor"]').getByTestId("seat-face").first();
  // a turn of hers in between (her outcome clears who is talked to) never decides the next tap
  let mark = await settle(wire, 300);
  await say(wire, "What is our runway?");
  // her turn's outcome (hands-free, the test browser's humming microphone talks over what she says)
  await expect
    .poll(() => read(wire).then(() => wire.log.some((m) => m.includes('"turn"') && m.includes("What is our runway?"))), {
      timeout: 30_000,
    })
    .toBe(true);
  await settle(wire, 1500);
  await seat.click();
  await expect(bar).toHaveText(/Hold to talk/, { timeout: 10_000 });
  await seat.click();
  await expect(bar).toHaveText(/Listening/, { timeout: 10_000 });
  mark = await settle(wire, 300);
  expect(mark).toBeGreaterThan(0);
});

test("B1-B4: a kept thread opens once on one click, keeps its date, the yes goes to the owner, a second thread has its own title", async ({ page }) => {
  test.setTimeout(300_000);
  await recorded(page);
  await page.goto("/");
  let wire = await talk(page);
  await keptAccounting(page, wire);
  await send(wire, { type: "dev_restart" });
  await send(wire, { type: "dev_no_open_items" }); // as the 17 Dec close: nothing recorded as open
  await page.waitForTimeout(500);
  await page.addInitScript(() => window.localStorage.removeItem("founderos.workspace.v1"));

  await page.goto("/");
  const before = (await threads(page)).find((t) => /accounting/i.test(t.title) && t.status === "kept");
  if (!before) throw new Error("no kept thread");
  const offer = page.getByTestId("continue-discussion");
  const button = offer.getByTestId("thread-continue").filter({ hasText: before.title }).first();
  await expect(button).toBeVisible({ timeout: 15_000 });
  wire = await talk(page);
  let mark = await settle(wire, 1200); // a new second, so a save would show in the date
  // B1: one click opens it; a second click while it opens is ignored; "Opening…" is shown
  await button.click();
  await button.click({ force: true }).catch(() => undefined);
  await expect(offer.getByText("Opening…")).toBeVisible({ timeout: 2_000 });
  const back = await heard(wire, (l) => l.speaker === "advisor" && l.text.startsWith("Back to "), mark, 30_000);
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await settle(wire, 3000);
  expect(wire.lines.slice(mark).filter((l) => l.text.startsWith("Back to ")).length, "openings said").toBe(1);
  // B3-fix5 C2: opened by its id on the voice socket (never its title as words)
  expect(wire.sent.filter((m) => m.includes('"open_thread"')).length, "open sent").toBe(1);
  expect(wire.sent.filter((m) => m.includes("Let's continue")).length, "no title sent").toBe(0);
  expect(back.text).toMatch(/Where would you like to start\?$/);
  // B3: opening it did not move its date
  const after = (await threads(page)).find((t) => t.id === before.id);
  if (!after) throw new Error("the thread is gone");
  expect(after.updated).toBe(before.updated);
  const day = (line: string) => /\bon (\d{1,2} [A-Z][a-z]{2})\b/.exec(line)?.[1];
  expect(day(after.line), after.line).toBe(day(before.line)); // "Open on 16 Dec" never becomes "on 17 Dec"
  mark = await settle(wire, 300);
  await say(wire, "Yes, let's start there.");
  // B2: nothing open, so a vague yes gets two or three points from the record to choose from
  const first = await heard(wire, (l) => l.speaker !== "you", mark, 30_000);
  expect(first.text, JSON.stringify(wire.lines.slice(mark))).toMatch(/^We could start with .+ or .+\. Which one\?$/);
  expect(wire.lines.slice(mark).filter((l) => /catch that|say it again|kill criteria/i.test(l.text))).toEqual([]);
  mark = await settle(wire, 1500);
  await say(wire, "Close the meeting");
  await heard(wire, has("keep this open for later?"), mark, 60_000);
  mark = await settle(wire, 1000);
  await say(wire, "Keep it open");
  await heard(wire, has("Thank you, everyone."), mark, 60_000);

  // B4: the same topic again, as a new discussion: its thread has a title of its own
  await page.goto("/");
  wire = await talk(page);
  await keptAccounting(page, wire, "Should we switch our accounting software before March?");
  const titles = (await threads(page)).filter((t) => /accounting/i.test(t.title) && t.status !== "dropped").map((t) => t.title);
  expect(titles.length).toBeGreaterThanOrEqual(2);
  expect(new Set(titles).size, titles.join(" | ")).toBe(titles.length);
  await send(wire, { type: "dev_drop_threads" });
  await page.waitForTimeout(500);
});

// Best effort if a test failed part-way: the threads it kept are dropped (fake models only).
test.afterEach(async ({ page }) => {
  await page.evaluate(() => window.__voice?.send(JSON.stringify({ type: "dev_drop_threads" }))).catch(() => undefined);
  await page.waitForTimeout(300);
});
