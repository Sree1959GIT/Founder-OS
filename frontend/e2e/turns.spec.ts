import { expect, test } from "@playwright/test";

// Founder re-test 42 and MEETING_SPEC §5 ("newest request wins"): a turn is taken at once in every phase. A plain
// question asked while a decision's team is being proposed is answered at once (no longer queued, as RW6 had it),
// and the Advisor then comes back to the proposal once. The same question asked twice is still answered, never queued.
test("a plain question during a team proposal is answered at once, then she returns to the proposal", async ({ page }) => {
  // The specs share one backend, and the smoke spec sets approval to Never in Settings: set the policy this test uses.
  const policy = await page.request.put("/api/settings", { data: { team_approval: "always" } });
  expect(policy.ok()).toBe(true);
  await page.goto("/#/boardroom");
  const ask = page.getByLabel("Ask the advisor");
  const advisor = page.getByRole("complementary", { name: "Executive Advisor", exact: true });

  await ask.fill("Should we open a Dubai office?");
  await ask.press("Enter");
  await expect(advisor.getByText(/Want a deeper look\?/).locator("visible=true").first()).toBeVisible({ timeout: 30_000 });
  // While the offer waits for an answer.
  await ask.fill("What is our runway?");
  await ask.press("Enter");
  await expect(ask).toHaveValue("");
  await expect(advisor.getByText(/Anyway, shall I bring in the team\?/).locator("visible=true").first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("queued")).toHaveCount(0);
});
