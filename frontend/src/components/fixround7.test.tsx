import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelAddResult, ModelListView, ModelRowView } from "@/lib/api";

/** Fix round 7 (founder test 9 Dec), F151 in Settings → AI model: a "not checked yet" row shows when it was last
 * tried and the provider's own reason; a second key for the same provider gets a quiet note. Fake keys only. */

const pending: ModelRowView = {
  id: "r1",
  preset: "gemini",
  provider: "Gemini",
  model: "gemini-3.8-flash",
  key: "•••9f3",
  enabled: true,
  status: "pending",
  status_text: "Not checked yet: provider busy, will retry · last tried 04:47",
  status_tip: "Gemini's limit is used up for now (Google error 429).",
  last_tried: "04:47",
  cooling_until: null,
  price_known: true,
};

const view: ModelListView = {
  rows: [pending],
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
      id: "groq",
      label: "Groq",
      custom_base_url: false,
      key_hint: "",
      models: [],
    },
    {
      id: "gemini",
      label: "Gemini",
      custom_base_url: false,
      key_hint: "",
      models: [],
    },
  ],
  key_shapes: [{ prefix: "AIza", preset: "gemini" }],
};

const addModel = vi.fn<(body: unknown) => Promise<ModelAddResult>>();
vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => view),
  addModel: (body: unknown) => addModel(body),
  orderModels: vi.fn(),
  setModelEnabled: vi.fn(),
  deleteModel: vi.fn(),
  setModelOptions: vi.fn(),
  setRowModel: vi.fn(),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");

describe("fix round 7: pending rows (F151)", () => {
  it("shows when the row was last tried, with the provider's reason in the status tooltip", async () => {
    render(<ModelListCard />);
    const status = await screen.findByTestId("model-status");
    expect(status).toHaveTextContent("last tried 04:47");
    expect(status).toHaveAttribute(
      "title",
      "Gemini's limit is used up for now (Google error 429).",
    );
  });

  it("a second key for the same provider gets a quiet note", async () => {
    addModel.mockResolvedValueOnce({
      ok: true,
      code: "ok",
      message: "Gemini · gemini-3.8-flash · key verified",
      hint: "Keys from the same account share one rate limit.",
      view: {
        ...view,
        rows: [
          pending,
          { ...pending, id: "r2", status: "ready", status_text: "Ready" },
        ],
      },
    });
    render(<ModelListCard />);
    fireEvent.change(await screen.findByTestId("add-key"), {
      target: { value: "AIzaFAKE-not-a-real-key-1111" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    const note = await screen.findByTestId("model-hint");
    expect(note).toHaveTextContent(
      "Keys from the same account share one rate limit.",
    );
    expect(note).not.toHaveAttribute("role", "alert");
  });
});
