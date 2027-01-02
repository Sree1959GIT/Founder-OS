import { expect, test, type Page } from "@playwright/test";

// Fix round 3 (founder test 8 Dec on 8bf629b). The real flow with the voice on, through the real backend and its real
// voice socket (tests/e2e_app.py: scripted model, fake recogniser and voice): Home → confirm → deeper look → agree the
// team → boardroom. The owner's words go over the voice socket, as when spoken.
// F118 (third time): no "Advisor answer" card in the conversation at any point of the meeting.
// F134: only the Advisor and the agreed team are seated (never all 11).

test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
    ...(process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {}),
  },
});

type Wire = { page: Page; said: string[]; seats: string[][]; log: string[] };

declare global {
  interface Window {
    __voice?: WebSocket;
    __voiceIn?: string[];
  }
}

async function voiceOn(page: Page): Promise<Wire> {
  // The page's own voice socket is kept so the test can speak through it and read what it receives.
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
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  await page.goto("/");
  await page.getByTestId("welcome").getByRole("button", { name: "Talk", exact: true }).click();
  const wire: Wire = { page, said: [], seats: [], log: [] };
  await expect.poll(() => read(wire).then(() => wire.log.some((m) => m.includes('"ready"'))), { timeout: 15_000 }).toBe(true);
  return wire;
}

async function read(wire: Wire) {
  const raw = await wire.page.evaluate(() => window.__voiceIn ?? []);
  wire.log = raw.map((m) => m.slice(0, 160));
  wire.said = [];
  wire.seats = [];
  for (const m of raw) {
    try {
      const msg = JSON.parse(m) as { type?: string; text?: string; outcome?: { seats?: string[] | null } };
      if (msg.type === "say" && msg.text) wire.said.push(msg.text);
      if (msg.type === "turn" && Array.isArray(msg.outcome?.seats)) wire.seats.push(msg.outcome.seats);
    } catch {
      // not JSON
    }
  }
}

/** The owner's words over the voice socket, as the recogniser would send them. */
async function say(wire: Wire, text: string) {
  await wire.page.evaluate((t) => window.__voice?.send(JSON.stringify({ type: "text", text: t })), text);
}

async function heard(wire: Wire, part: string | RegExp, timeout = 30_000) {
  await expect
    .poll(async () => {
      await read(wire);
      return wire.said.some((t) => (typeof part === "string" ? t.includes(part) : part.test(t)));
    }, { timeout })
    .toBe(true)
    .catch((e) => {
      throw new Error(`${String(e)}\n${wire.log.join("\n")}`);
    });
}

test("F118 and F134: Home → confirm → deeper look → agree the team → boardroom, voice on: no answer card, only the agreed team", async ({ page }) => {
  const wire = await voiceOn(page);
  await say(wire, "Should we open a Dubai office?");
  await heard(wire, "Want a deeper look?");
  await say(wire, "Yes");
  await heard(wire, "Anyone else, or fewer?");
  await say(wire, "That's fine");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await expect.poll(async () => (await read(wire), wire.seats.length), { timeout: 15_000 }).toBeGreaterThan(0);
  const agreed = wire.seats[wire.seats.length - 1] ?? [];
  expect(agreed.length).toBeGreaterThanOrEqual(2);
  expect(agreed.length).toBeLessThan(11);
  // The team works and presents: the round ends with the question to the owner.
  await heard(wire, "Do you agree with the findings", 60_000);
  const table = page.getByTestId("boardroom-table");
  await expect.poll(async () => Number(await table.getAttribute("data-seats")), { timeout: 10_000 }).toBe(1 + agreed.length);
  await expect(page.getByLabel("Advisor answer")).toHaveCount(0);
  await expect(page.getByText(/\[decisions\/[^\]]*\.md\]/)).toHaveCount(0);
  // Back on Home the conversation has no answer card either (the run was started there, before the seats were filled).
  await page.evaluate(() => {
    window.location.hash = "#/";
  });
  await expect(page.getByTestId("welcome")).toBeVisible();
  await expect(page.getByLabel("Advisor answer")).toHaveCount(0);
});

// B4-fix7 F52: a subject raised again after it was dropped is the same discussion, so this one's open meeting would be
// offered ("Pick that up, or is this new?") to the next spec, which shares this backend (fake models only).
test.afterEach(async ({ page }) => {
  await page.evaluate(() => window.__voice?.send(JSON.stringify({ type: "dev_drop_threads" }))).catch(() => undefined);
  await page.waitForTimeout(300);
});
