import { expect, test, type Page } from "@playwright/test";

// MEETING_SPEC §11.25 (F98, F100, F102), founder test 6 Dec: Home is only the Advisor and the owner. The moment the
// team is agreed, or the owner asks for any agent, she says "Let's go to the boardroom." and the app moves there before
// any introduction or agent line. Team approval ON. The real backend with a scripted model (tests/e2e_app.py).

async function home(page: Page) {
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  await page.goto("/");
  await expect(page.getByTestId("welcome")).toBeVisible();
}

async function ask(page: Page, text: string) {
  const box = page.getByLabel("What are you deciding?");
  await box.fill(text);
  await box.press("Enter");
}

const AGENT_ON_HOME = /Team:|Let me bring in the team|here\. What shall I|I'll rank what matters/;

test("11.25: the agreed team is met in the boardroom, seated, and no agent speaks on Home", async ({ page }) => {
  await home(page);
  const welcome = page.getByTestId("welcome");
  await ask(page, "Should we open a Dubai office?");
  await expect(welcome.getByText(/Want a deeper look\?/).first()).toBeVisible({ timeout: 30_000 });
  await ask(page, "Yes");
  await expect(welcome.getByText(/Anyone else, or fewer\?/).first()).toBeVisible({ timeout: 30_000 });
  await expect(welcome).not.toContainText(AGENT_ON_HOME);
  await ask(page, "Good to go");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await expect(page.getByTestId("boardroom")).toBeVisible();
  const table = page.getByTestId("boardroom-table");
  await expect.poll(async () => Number(await table.getAttribute("data-seats")), { timeout: 30_000 }).toBeGreaterThanOrEqual(3);
  await expect(table.getByTestId("seat").first()).toBeVisible();
});

test("11.25: 'take me to the boardroom' always navigates", async ({ page }) => {
  await home(page);
  await ask(page, "You didn't take me to the boardroom");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await expect(page.getByTestId("boardroom")).toBeVisible();
  await page.goto("/");
  await ask(page, "Take me to the boardroom");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
});

test("11.25 and 11.28: asking for an agent (even misheard) moves to the boardroom first, never a decision", async ({ page }) => {
  await home(page);
  await ask(page, "speed to Prioritiser");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  await expect(page.getByTestId("boardroom")).toBeVisible();
  await expect(page.getByText(/Want a deeper look\?/)).toHaveCount(0);
  // B2a: the first hand-over names her and her role
  await expect(page.getByText(/bring in Sarah, our Prioritiser/).first()).toBeVisible({ timeout: 15_000 });
});
