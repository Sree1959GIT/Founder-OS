import { expect, test, type Page } from "@playwright/test";
test.use({ launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"], executablePath: "/opt/pw-browsers/chromium" } });
declare global { interface Window { __voice?: WebSocket; __voiceIn?: string[]; } }
async function voiceOn(page: Page) {
  await page.addInitScript(() => {
    const Native = window.WebSocket; window.__voiceIn = [];
    class R extends Native { constructor(u: string | URL, p?: string | string[]) { super(u, p); if (String(u).includes("/ws/voice")) { window.__voice = this; this.addEventListener("message", (e: MessageEvent) => { if (typeof e.data === "string") window.__voiceIn?.push(e.data); }); } } }
    window.WebSocket = R as typeof WebSocket;
  });
  await page.request.put("/api/settings", { data: { team_approval: "always" } });
  await page.goto("/");
  await page.getByTestId("welcome").getByRole("button", { name: "Talk", exact: true }).click();
  await page.waitForTimeout(3000);
}
const log = async (page: Page) => (await page.evaluate(() => window.__voiceIn ?? [])).filter((m) => !m.includes('"metrics"') && !m.includes('"level"'));
const say = (page: Page, text: string) => page.evaluate((t) => window.__voice?.send(JSON.stringify({ type: "text", text: t })), text);
async function until(page: Page, part: string, t = 60000) { await expect.poll(async () => (await log(page)).some((m) => m.includes(part)), { timeout: t }).toBe(true); }
test("probe A1", async ({ page }) => {
  test.setTimeout(240_000);
  await voiceOn(page);
  await say(page, "Should we open a Dubai office?"); await until(page, "Want a deeper look?");
  await say(page, "Yes"); await until(page, "Anyone else, or fewer?");
  await say(page, "That's fine"); await until(page, "Do you agree with the findings", 90000);
  await page.waitForTimeout(1500);
  const mark = (await log(page)).length;
  await say(page, "Speak to Prioritiser.");
  await page.waitForTimeout(12000);
  for (const m of (await log(page)).slice(mark)) console.log("A1>", m.slice(0, 300));
  const seat = await page.locator('[data-seat="prioritiser"], [data-agent="prioritiser"]').count();
  console.log("SEAT", seat);
});
