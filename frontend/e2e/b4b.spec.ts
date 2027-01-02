import { expect, test } from "@playwright/test";

// B4b (A9, founder 17 Dec): a tab opened with voice on has no sound before the first tap. The opening is shown at once,
// and played once, on that tap. Real frontend, backend and voice socket (tests/e2e_app.py: fake models and voice). A
// browser test cannot turn voice on without a click, so the page's audio is held "suspended" until `__allow` is set, as
// Chrome holds it before the first tap.

test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
    ...(process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {}),
  },
});

const GREETING = /^(?:Good (?:morning|afternoon|evening|night)\b|What should I call you\?)/;

test("A9: blocked sound shows the opening, and the first tap plays it once", async ({ page }) => {
  await page.addInitScript(() => {
    const w = window as unknown as { __in: string[]; __out: string[]; __ws?: WebSocket; __allow: boolean };
    w.__in = [];
    w.__out = [];
    w.__allow = false;
    const Native = window.WebSocket;
    class Recorded extends Native {
      constructor(url: string | URL, protocols?: string | string[]) {
        super(url, protocols);
        if (!String(url).includes("/ws/voice")) return;
        w.__ws = this;
        this.addEventListener("message", (e: MessageEvent) => {
          if (typeof e.data === "string") w.__in.push(e.data);
        });
      }
      send(data: string | ArrayBufferLike | Blob | ArrayBufferView) {
        if (typeof data === "string") w.__out.push(data);
        super.send(data as string);
      }
    }
    window.WebSocket = Recorded as typeof WebSocket;
    const state = Object.getOwnPropertyDescriptor(BaseAudioContext.prototype, "state");
    Object.defineProperty(BaseAudioContext.prototype, "state", {
      configurable: true,
      get(this: BaseAudioContext) {
        return w.__allow ? (state?.get?.call(this) as AudioContextState) : "suspended";
      },
    });
  });
  type Msg = { type?: string; text?: string; sound?: boolean };
  const wire = async (which: "__in" | "__out"): Promise<Msg[]> =>
    (await page.evaluate((k) => (window as unknown as Record<string, string[]>)[k] ?? [], which)).map((m) => JSON.parse(m) as Msg);
  const said = async () => (await wire("__in")).filter((m) => m.type === "say" && GREETING.test(m.text ?? "")).length;

  // voice on from the boardroom, then the app as freshly started, then Home: nobody has tapped there yet
  await page.goto("/#/boardroom");
  await page.getByTestId("seat-face").first().click();
  await expect.poll(async () => (await wire("__in")).some((m) => m.type === "ready"), { timeout: 15_000 }).toBe(true);
  await page.evaluate(() => {
    const ws = (window as unknown as { __ws?: WebSocket }).__ws;
    ws?.send(JSON.stringify({ type: "mode", mode: "ptt" }));
    ws?.send(JSON.stringify({ type: "dev_new_app" }));
  });
  await page.waitForTimeout(500);
  await page.goto("/#/");
  await expect.poll(async () => (await wire("__in")).filter((m) => m.type === "opening").length, { timeout: 15_000 }).toBe(1);
  expect(await said()).toBe(0);
  const [opening] = (await wire("__in")).filter((m) => m.type === "opening");
  await expect(page.getByText((opening?.text ?? "").split(".")[0] ?? "", { exact: false }).first()).toBeVisible();

  await page.evaluate(() => ((window as unknown as { __allow: boolean }).__allow = true));
  await page.mouse.click(3, 3);
  await expect.poll(said, { timeout: 15_000 }).toBe(1);
  await page.mouse.click(3, 3);
  await page.waitForTimeout(2000);
  expect(await said()).toBe(1);
  expect((await wire("__out")).filter((m) => m.type === "opening_played")).toHaveLength(1);
});
