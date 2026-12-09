import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelListView, ModelRowView } from "@/lib/api";

/** Fix round 9 (founder test 9 Dec 21:31-21:49 IST), F154 finished: a used-up free tier reads "Free-tier limit
 * reached · back at hh:mm" (or "… until the provider resets it"), never "busy" and never "Rate limited". Fake keys
 * only. */

const row: ModelRowView = {
  id: "r1",
  preset: "gemini",
  provider: "Gemini",
  model: "gemini-3.8-flash",
  key: "•••9f3",
  enabled: true,
  status: "pending",
  status_text: "Free-tier limit reached · until the provider resets it",
  cooling_until: null,
  price_known: true,
  limited: true,
  back_at: new Date(2026, 11, 9, 16, 5, 0).getTime() / 1000,
};

const view: ModelListView = {
  rows: [row],
  local: { provider: "Local", model: "qwen3:8b", title: "Qwen on our server", status: "ready", status_text: "Ready" },
  mode: "fallback",
  local_only: false,
  secret_ready: true,
  secret_problem: null,
  providers: [{ id: "gemini", label: "Gemini", custom_base_url: false, key_hint: "", models: [] }],
};

vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => view),
  addModel: vi.fn(),
  orderModels: vi.fn(),
  setModelEnabled: vi.fn(),
  deleteModel: vi.fn(),
  setModelOptions: vi.fn(),
  setRowModel: vi.fn(),
  testModelRow: vi.fn(),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");

describe("fix round 9: a free-tier limit is said as such (F154)", () => {
  it("shows Free-tier limit reached, never busy or Rate limited", async () => {
    render(<ModelListCard />);
    const status = await screen.findByTestId("model-status");
    expect(status).toHaveTextContent("Free-tier limit reached · until the provider resets it");
    expect(status).not.toHaveTextContent(/busy|Rate limited/i);
  });
});
