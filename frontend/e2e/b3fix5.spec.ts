import { expect, test, type Page } from "@playwright/test";

// B3-fix5 (founder's live test 17 Dec, real qwen3:8b on 59bf965): through the real frontend, the real backend and its
// voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice). Each test fails on 59bf965.
// C2 the Home card opens a thread by its id, whatever its title says ("Go ahead with sorry I didn't"), moves to the
// boardroom with "Still open … Shall we start there?", and "Yes, let's start there." goes to the item's owner.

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


test("C2: the Home card opens a thread with a broken title in the boardroom, and the yes goes to the owner", async ({ page }) => {
  test.setTimeout(300_000);
  await recorded(page);
  await page.goto("/");
  let wire = await talk(page);
  await keptAccounting(page, wire);
  await send(wire, { type: "dev_restart" });
  await send(wire, { type: "dev_thread_title", title: "Go ahead with sorry I didn't" }); // as the 17 Dec echo left it
  await page.waitForTimeout(500);
  await page.addInitScript(() => window.localStorage.removeItem("founderos.workspace.v1"));

  await page.goto("/");
  const kept = (await threads(page)).find((t) => t.title === "Go ahead with sorry I didn't" && t.status === "kept");
  if (!kept) throw new Error("no kept thread");
  expect(kept.open_items.length, "the close left items open").toBeGreaterThan(0);
  const button = page.getByTestId("continue-discussion").getByTestId("thread-continue").filter({ hasText: kept.title }).first();
  await expect(button).toBeVisible({ timeout: 15_000 });
  wire = await talk(page);
  let mark = await settle(wire, 600);
  await button.click();
  const back = await heard(wire, (l) => l.speaker === "advisor" && l.text.startsWith("Back to "), mark, 30_000);
  expect(back.text).toMatch(/Still open: .+\. Shall we start there\?$/);
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  expect(wire.lines.slice(mark).filter((l) => /mix-up|didn't follow|catch that/i.test(l.text))).toEqual([]);
  mark = await settle(wire, 1500);
  await say(wire, "Yes, let's start there.");
  const first = await heard(wire, (l) => l.speaker !== "you", mark, 30_000);
  expect(first.speaker, JSON.stringify(wire.lines.slice(mark))).not.toBe("advisor"); // the item's owner answers
  await send(wire, { type: "dev_drop_threads" });
  await page.waitForTimeout(500);
});

// Best effort if a test failed part-way: the threads it kept are dropped (fake models only).
test.afterEach(async ({ page }) => {
  await page.evaluate(() => window.__voice?.send(JSON.stringify({ type: "dev_drop_threads" }))).catch(() => undefined);
  await page.waitForTimeout(300);
});
