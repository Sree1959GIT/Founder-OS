import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelListView, ModelRowView } from "@/lib/api";

/** Fix round 8 (founder test 9 Dec), F154 in Settings → AI model: each row has a "Test" button that checks the key
 * now and shows the result in the row, and a 429 reads "Rate limited · back at hh:mm", never "provider busy" (the
 * Gemini row said "busy" while Market Scout's seat said Gemini hit its per-minute limit). Fake keys only. */

const backAt = new Date(2026, 11, 9, 7, 16, 0).getTime() / 1000;

const limited: ModelRowView = {
  id: "r1",
  preset: "gemini",
  provider: "Gemini",
  model: "gemini-3.8-flash",
  key: "•••9f3",
  enabled: true,
  status: "pending",
  status_text: "Not checked yet: provider busy, will retry · last tried 07:15",
  cooling_until: null,
  price_known: true,
  limited: true,
  back_at: backAt,
};

const view = (row: ModelRowView): ModelListView => ({
  rows: [row],
  local: {
    provider: "Local",
    model: "qwen3:8b",
    title: "Qwen on our server",
    status: "ready",
    status_text: "Ready",
  },
  mode: "fallback",
  local_only: false,
  secret_ready: true,
  secret_problem: null,
  providers: [
    {
      id: "gemini",
      label: "Gemini",
      custom_base_url: false,
      key_hint: "",
      models: [],
    },
  ],
});

const testModelRow = vi.fn<(id: string) => Promise<ModelListView>>();
vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => view(limited)),
  addModel: vi.fn(),
  orderModels: vi.fn(),
  setModelEnabled: vi.fn(),
  deleteModel: vi.fn(),
  setModelOptions: vi.fn(),
  setRowModel: vi.fn(),
  testModelRow: (id: string) => testModelRow(id),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");

describe("fix round 8: the model rows tell the truth (F154)", () => {
  it("a 429 reads Rate limited · back at hh:mm, never provider busy", async () => {
    render(<ModelListCard />);
    const status = await screen.findByTestId("model-status");
    expect(status).toHaveTextContent("Rate limited · back at 07:16");
    expect(status).not.toHaveTextContent(/busy/i);
  });

  it("the row's Test button checks the key now and shows the result in the row", async () => {
    testModelRow.mockResolvedValueOnce(
      view({
        ...limited,
        status: "ready",
        status_text: "Ready",
        limited: false,
        back_at: null,
        test: { ok: true, text: "Works · tested 07:17", at: "07:17" },
      }),
    );
    render(<ModelListCard />);
    fireEvent.click(await screen.findByTestId("row-test"));
    expect(testModelRow).toHaveBeenCalledWith("r1");
    expect(await screen.findByTestId("row-test-result")).toHaveTextContent(
      "Works · tested 07:17",
    );
    expect(screen.getByTestId("model-status")).toHaveTextContent("Ready");
  });
});
