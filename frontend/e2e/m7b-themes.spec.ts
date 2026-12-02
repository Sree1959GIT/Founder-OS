import { expect, test, type Page } from "@playwright/test";

/**
 * M7b re-test fixes F29 and F30: one theme for the whole app, Light and Dark, at 1440 px and 390 px, for Welcome, the
 * Boardroom, Activity, Decisions and Settings. Screenshots go to E2E_SHOTS when it is set.
 */
const shots = process.env.E2E_SHOTS;

/** WCAG contrast of two "rgb(r, g, b)" colours. */
function contrast(a: string, b: string): number {
  const lum = (c: string) => {
    const [r, g, bl] = (c.match(/\d+(\.\d+)?/g) ?? ["0", "0", "0"]).slice(0, 3).map(Number).map((v) => {
      const s = v / 255;
      return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * (r ?? 0) + 0.7152 * (g ?? 0) + 0.0722 * (bl ?? 0);
  };
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return ((hi ?? 0) + 0.05) / ((lo ?? 0) + 0.05);
}

async function colours(page: Page) {
  return page.evaluate(() => {
    const bg = getComputedStyle(document.body).backgroundColor;
    const header = getComputedStyle(document.querySelector("header") as Element).backgroundColor;
    const text = getComputedStyle(document.body).color;
    const muted = document.querySelector(".text-muted-foreground");
    return { bg, header, text, muted: muted ? getComputedStyle(muted).color : text, theme: document.documentElement.dataset.theme };
  });
}

for (const theme of ["light", "dark"] as const) {
  for (const [name, width, height] of [
    ["desktop", 1440, 900],
    ["phone", 390, 844],
  ] as const) {
    test(`F30 ${theme} theme on every page (${name})`, async ({ browser }) => {
      const context = await browser.newContext({ viewport: { width, height }, deviceScaleFactor: shots ? 2 : 1, hasTouch: name === "phone" });
      await context.addInitScript((t) => window.localStorage.setItem("founderos.theme.v1", t), theme);
      const page = await context.newPage();
      expect((await page.request.put("/api/settings", { data: { team_approval: "never" } })).ok()).toBe(true);
      await page.goto("/");
      await expect(page.getByTestId("welcome")).toBeVisible();
      await page.waitForTimeout(700);
      const first = await colours(page);
      expect(first.theme).toBe(theme);
      expect(contrast(first.text, first.bg), "body text AA").toBeGreaterThanOrEqual(4.5);
      expect(contrast(first.muted, first.bg), "muted text AA").toBeGreaterThanOrEqual(4.5);
      if (shots) await page.screenshot({ path: `${shots}/${theme}-welcome-${name}.png` });

      await page.getByLabel("What are you deciding?").fill("Should we open a Dubai office?");
      await page.getByRole("button", { name: /^Ask/ }).click();
      // M7g-2a: the team is agreed on Home first ("Anyone else, or fewer?"), then the boardroom opens.
      await page.getByTestId("team-approval").getByRole("button", { name: /Approve and run/ }).click();
      await expect(page.getByTestId("boardroom")).toBeVisible();
      await expect(page.getByTestId(name === "phone" ? "options-phone" : "options-panel").getByTestId("option-leading")).toBeVisible({ timeout: 30_000 });
      await page.waitForTimeout(500);
      const boardroom = await colours(page);
      expect(boardroom).toEqual(first); // F29/F30: the same scheme as Welcome
      if (shots) await page.screenshot({ path: `${shots}/${theme}-boardroom-${name}.png` });
      // The scenario chart's lines and ticks take the theme's colours (read at run time, not var() in SVG).
      const tick = page.locator(".recharts-cartesian-axis-tick-value").first();
      if (await tick.count()) {
        const fill = await tick.getAttribute("fill");
        expect(fill ?? "", "chart ticks use a real colour").toMatch(/^#/);
      }
      if (shots && name === "desktop") await page.screenshot({ path: `${shots}/${theme}-boardroom-full-${name}.png`, fullPage: true });

      for (const [hash, label] of [
        ["#/activity", "activity"],
        ["#/memo", "decisions"],
        ["#/settings", "settings"],
      ] as const) {
        await page.goto(`/${hash}`);
        await page.waitForTimeout(500);
        expect(await colours(page), label).toEqual(first);
        if (shots) await page.screenshot({ path: `${shots}/${theme}-${label}-${name}.png` });
      }

      // F29: back to the Boardroom after Activity and Decisions: the same colours as the first visit.
      await page.goto("/#/boardroom");
      await expect(page.getByTestId("boardroom")).toBeVisible();
      expect(await colours(page)).toEqual(boardroom);
      await context.close();
    });
  }
}

test("F30 the toggle switches every page and is remembered; a first visit follows the system", async ({ browser }) => {
  const context = await browser.newContext({ colorScheme: "dark" });
  const page = await context.newPage();
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.getByTestId("theme-toggle").click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.goto("/#/settings");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  // F31: Home and the logo go back to Welcome
  await page.getByTestId("logo-home").click();
  await expect(page.getByTestId("welcome")).toBeVisible();
  await page.goto("/#/memo");
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByTestId("welcome")).toBeVisible();
  await context.close();
});
