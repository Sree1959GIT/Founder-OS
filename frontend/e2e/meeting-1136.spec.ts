import { expect, test, type Page } from "@playwright/test";

// MEETING_SPEC §11.36 (F111), founder test 6 Dec: asking for an agent who is not at the table seats it ("The Prioritiser
// isn't at the table yet. I'll bring them in." then "Prioritiser here."), and it speaks with its own face lit. The
// Advisor's face is never lit for another agent's line (11.4). Team approval ON.

test.use({
  launchOptions: {
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"],
    ...(process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {}),
  },
});

async function ask(page: Page, label: string, text: string) {
  const box = page.getByLabel(label);
  await box.fill(text);
  await box.press("Enter");
}

async function toMeeting(page: Page) {
  expect((await page.request.put("/api/settings", { data: { team_approval: "always" } })).ok()).toBe(true);
  await page.goto("/");
  const welcome = page.getByTestId("welcome");
  await ask(page, "What are you deciding?", "Should we open a Dubai office?");
  await expect(welcome.getByText(/Want a deeper look\?/).first()).toBeVisible({ timeout: 30_000 });
  await ask(page, "What are you deciding?", "Yes");
  await expect(welcome.getByText(/Anyone else, or fewer\?/).first()).toBeVisible({ timeout: 30_000 });
  await ask(page, "What are you deciding?", "No, that's fine");
  await expect(page).toHaveURL(/#\/boardroom$/, { timeout: 15_000 });
  const table = page.getByTestId("boardroom-table");
  await expect.poll(async () => Number(await table.getAttribute("data-seats")), { timeout: 30_000 }).toBeGreaterThanOrEqual(3);
  return table;
}

test("11.36: asking for an agent who is not at the table seats it (real backend)", async ({ page }) => {
  const table = await toMeeting(page);
  const prioritiser = table.locator('[data-testid="seat"][data-type="prioritiser"]');
  await expect(prioritiser).toHaveCount(0); // the agreed team has no Prioritiser
  const before = Number(await table.getAttribute("data-seats"));
  await ask(page, "Ask the advisor", "I want to speak to the Prioritiser");
  // B2 A1 (founder, 13 Dec): one hand-in: "The Prioritiser is joining us.", then "Sarah, the Prioritiser, has joined."
  await expect(page.getByText("The Prioritiser is joining us.").first()).toBeVisible({ timeout: 15_000 });
  await expect(prioritiser).toHaveCount(1, { timeout: 15_000 }); // her seat appears at the table
  await expect.poll(async () => Number(await table.getAttribute("data-seats"))).toBe(before + 1);
  await expect(page.getByText("Sarah, the Prioritiser, has joined.").first()).toBeVisible({ timeout: 15_000 });
});

test("11.36: the new member's face is lit while she speaks, never the Advisor's (voice)", async ({ page }) => {
  // B1 (Context & deliberation, part 8 d): the voice socket is scripted as the backend now sends it. The turn's outcome
  // keeps the seats on screen; the line announcing her carries the record's seats, so her seat appears with it (never
  // before, and never because she speaks: the screen has no seat logic of its own). Then her line lights her face.
  let send: (m: Record<string, unknown>) => void = () => undefined;
  let connected = false;
  await page.routeWebSocket(/\/ws\/voice/, (ws) => {
    connected = true;
    send = (m) => ws.send(JSON.stringify(m));
    ws.onMessage(() => undefined); // the mic's audio and the client's controls are not needed here
    send({ type: "ready", session_id: "ses_1136", status: {} });
    send({ type: "state", state: "idle" });
  });
  await page.goto("/");
  await page.getByTestId("welcome").getByRole("button", { name: "Talk", exact: true }).click();
  await expect.poll(() => connected, { timeout: 15_000 }).toBe(true);
  await page.evaluate(() => {
    window.location.hash = "#/boardroom";
  });
  await expect(page.getByTestId("boardroom")).toBeVisible();
  const table = page.getByTestId("boardroom-table");
  const seated = ["financial_analyst", "market_scout"];
  const outcome = { session_id: "ses_1136", reply: "", talking_to: "prioritiser", seats: seated };
  send({ type: "turn", text: "I want to speak to the Prioritiser", outcome });
  const seat = table.locator('[data-testid="seat"][data-type="prioritiser"]');
  await expect(seat).toHaveCount(0); // not before the line that announces her
  const withHer = [...seated, "prioritiser"];
  send({ type: "say", lane: "conversation", text: "The Prioritiser isn't at the table yet. I'll bring them in.", speaker: "advisor", name: "Advisor", seats: withHer });
  send({ type: "state", state: "speaking" });
  const advisorFace = table.locator('[data-testid="seat"][data-type="advisor"] [data-speaking="true"]');
  await expect(advisorFace).toHaveCount(1); // her own line: her face
  await expect(seat).toHaveCount(1, { timeout: 10_000 }); // the seat comes with its announcement
  send({ type: "say", lane: "conversation", text: "Prioritiser here.", speaker: "prioritiser", name: "Prioritiser" });
  await expect(seat.locator('[data-speaking="true"]')).toHaveCount(1);
  await expect(advisorFace).toHaveCount(0); // never the Advisor's face for another agent's line
  await expect(seat.getByTestId("speaking-tag")).toBeVisible();
  // The next outcome carries the same record: still one seat, still hers lit.
  send({ type: "turn", text: "", outcome: { ...outcome, seats: withHer } });
  await expect(seat).toHaveCount(1);
  await expect(seat.locator('[data-speaking="true"]')).toHaveCount(1);
  await expect(advisorFace).toHaveCount(0);
});
