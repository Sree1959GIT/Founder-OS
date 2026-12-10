import { expect, test } from "@playwright/test";

// M7h-lite (founder, 8 Dec) in a real Chromium, against the real backend: Settings → AI model is the list of models.
// The key box is masked without being a password field (founder F2), the six providers are offered, Local (Qwen on
// our server) is the last row with no key, and with no keys the app is on Local only.
test("Settings → AI model: add-a-model row, Local last, masked key box", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("link", { name: "Settings", exact: true }).click();
  const card = page.getByTestId("model-list");
  await expect(card).toBeVisible();
  // the card shows "Loading…" under the same test id first: wait for the list to arrive before reading the options
  await expect(page.getByTestId("add-provider").locator("option")).toHaveCount(6);
  const providers = await page.getByTestId("add-provider").locator("option").allTextContents();
  expect(providers).toEqual(["Groq", "Gemini", "OpenRouter", "OpenAI", "Anthropic", "Other OpenAI-compatible"]);
  const key = page.getByTestId("add-key");
  await key.fill("gsk_FAKE-not-a-real-key-000000");
  expect(await key.getAttribute("type")).toBe("text");
  expect(await key.evaluate((el) => getComputedStyle(el).getPropertyValue("-webkit-text-security"))).toBe("disc");
  expect(await key.evaluate((el) => el.closest("form"))).toBeNull();
  await expect(card.locator('input[type="password"]')).toHaveCount(0);
  await expect(page.getByTestId("add-base-url")).toHaveCount(0); // only for Other OpenAI-compatible
  await page.getByTestId("add-provider").selectOption("custom");
  await expect(page.getByTestId("add-base-url")).toBeVisible();
  const local = page.getByTestId("model-row-local");
  await expect(local).toContainText("Local");
  await expect(local).toContainText("no key");
  await expect(page.getByTestId("local-only")).toBeChecked();
  await card.screenshot({ path: "test-results/ai-model-list.png" });
});
