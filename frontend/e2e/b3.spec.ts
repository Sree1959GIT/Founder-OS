import { expect, test, type Page } from "@playwright/test";
import { answeredBy } from "./holds";

// B3 (threads, memory and intent): through the real frontend, the real backend and its voice socket (tests/e2e_app.py:
// scripted model, fake recogniser and voice). A Dubai meeting is kept open; after a restart (the dev control
// `dev_restart`, fake models only: what an app restart forgets) the Decisions page lists the thread as kept open, and
// Home offers "Continue a discussion": Continue re-seats the team with no introductions and says where it stands.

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
  }
}

async function recorded(page: Page) {
  await page.addInitScript(() => {
    const Native = window.WebSocket;
    window.__voiceIn = [];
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
  });
}

async function talk(page: Page): Promise<Wire> {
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
const INTRODUCTION = /has joined\.|is joining us\.|^Hello\.|^Hi\. I'll| here\.$/;

test("B3 A1-A4: a Dubai meeting kept open is listed on Decisions and continued from Home with no introductions", async ({ page }) => {
  test.setTimeout(240_000);
  await recorded(page);
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  await page.goto("/");
  let wire = await talk(page);
  await say(wire, "Should we open a Dubai office?");
  await heard(wire, has("Want a deeper look?"));
  await say(wire, "Yes");
  // a Dubai thread kept open by an earlier spec: she asks once, never merges it silently (A3)
  await heard(wire, (l) => l.text.includes("Anyone else, or fewer?") || l.text.includes("Pick that up, or is this new?"));
  await read(wire);
  if (wire.lines.some((l) => l.text.includes("Pick that up, or is this new?"))) {
    const mark = wire.lines.length;
    await say(wire, "It's new.");
    await heard(wire, has("Anyone else, or fewer?"), mark);
  }
  await say(wire, "That's fine");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await heard(wire, has("Do you agree with the findings"), 0, 90_000);
  await expect(page.getByTestId("caption-bar")).toContainText("Do you agree with the findings", { timeout: 60_000 });
  await page.waitForTimeout(1500);
  await read(wire);
  let mark = wire.lines.length;
  // checklist step 2 (B3-fix item 13): a one-to-one question before the meeting is kept open
  await say(wire, "George, what would one remote rep cost us?");
  await heard(wire, answeredBy("financial_analyst"), mark, 60_000);
  await page.waitForTimeout(1500);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Close the meeting");
  await heard(wire, has("keep this open for later?"), mark, 60_000);
  await page.waitForTimeout(1000);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Keep it open");
  await heard(wire, has("Thank you, everyone."), mark, 60_000);
  await send(wire, { type: "dev_restart" });
  await page.waitForTimeout(500);
  // B3-fix item 13: a restarted app opens with nothing kept in the browser (F43 clears it once the backend restarted)
  await page.addInitScript(() => window.localStorage.removeItem("founderos.workspace.v1"));

  // A4: the Decisions page lists the thread with its status
  await page.goto("/#/memo");
  const list = page.getByTestId("thread-list");
  await expect(list).toContainText("Dubai", { timeout: 15_000 });
  await expect(list).toContainText("Kept open");

  // A2: Home offers "Continue a discussion"; Continue re-seats the team, says where it stands, no introductions.
  // B3-fix item 13: an app restart opens a fresh window too (nothing kept in the browser): the table's title and
  // the options come back from the thread, never "Your next decision" over an empty "Options so far".
  await page.goto("/");
  const offer = page.getByTestId("continue-discussion");
  await expect(offer).toContainText("Continue a discussion", { timeout: 15_000 });
  await expect(offer.getByTestId("thread-continue").first()).toContainText("Dubai");
  await expect(offer.getByTestId("thread-new")).toBeVisible();
  wire = await talk(page);
  await read(wire);
  mark = wire.lines.length;
  // B3-fix item 13: said, as the founder did ("Continue a discussion."), not clicked
  await say(wire, "Continue a discussion.");
  const back = await heard(wire, (l) => l.speaker === "advisor" && /^Back to .*Dubai/.test(l.text), mark, 30_000);
  expect(back.text.endsWith("?")).toBe(true); // where it stands, then the open item to start from
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await expect(page.getByTestId("boardroom-table").getByTestId("table-topic")).toContainText("Dubai", { timeout: 15_000 });
  await expect(page.getByTestId("boardroom-table").getByTestId("table-topic")).not.toContainText("Your next decision");
  await expect(page.getByTestId("options-panel").getByTestId("option-leading")).toBeVisible({ timeout: 15_000 });
  await page.waitForTimeout(3000);
  await read(wire);
  const after = wire.lines.slice(mark);
  expect(after.filter((l) => l.speaker !== "advisor" && INTRODUCTION.test(l.text))).toEqual([]);
  expect(after.filter((l) => /Is that right\?|Got it/.test(l.text))).toEqual([]);

  // the meeting is closed, then this spec's threads are dropped: the specs after it share this backend
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Close the meeting");
  await heard(wire, has("keep this open for later?"), mark, 60_000);
  await page.waitForTimeout(1000);
  await read(wire);
  mark = wire.lines.length;
  await say(wire, "Keep it open");
  await heard(wire, has("Thank you, everyone."), mark, 60_000);
  await send(wire, { type: "dev_drop_threads" });
  await page.waitForTimeout(500);
});

// Best effort if the test failed part-way: the threads it kept are dropped (fake models only).
test.afterEach(async ({ page }) => {
  await page.evaluate(() => window.__voice?.send(JSON.stringify({ type: "dev_drop_threads" }))).catch(() => undefined);
  await page.waitForTimeout(300);
});
