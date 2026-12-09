import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelListView } from "@/lib/api";

/** Fix round 6 (founder test, 9 Dec): F143 in Settings → AI model. Fake keys and fake models only. */

const view: ModelListView = {
  rows: [
    {
      id: "r1",
      preset: "groq",
      provider: "Groq",
      model: "openai/gpt-oss-140b",
      models: ["openai/gpt-oss-140b", "moonshotai/kimi-k3", "qwen/qwen4-32b-preview"],
      note: "Groq no longer offers openai/gpt-oss-120b, so this row now uses openai/gpt-oss-140b.",
      key: "•••7aa",
      enabled: true,
      status: "ready",
      status_text: "Ready",
      cooling_until: null,
      price_known: true,
    },
  ],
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
    { id: "groq", label: "Groq", custom_base_url: false, key_hint: "", models: [] },
  ],
  key_shapes: [{ prefix: "gsk_", preset: "groq" }],
};

const setRowModel = vi.fn(async (_id: string, model: string) => ({
  ...view,
  rows: [{ ...view.rows[0], model, note: "" }],
}));
vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => view),
  addModel: vi.fn(),
  orderModels: vi.fn(),
  setModelEnabled: vi.fn(),
  setRowModel: (id: string, model: string) => setRowModel(id, model),
  deleteModel: vi.fn(),
  setModelOptions: vi.fn(),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");

describe("fix round 6: live model lists (F143)", () => {
  it("shows the picked model with a dropdown of the live list, and the quiet re-pick note", async () => {
    render(<ModelListCard />);
    const select = (await screen.findByTestId("row-model")) as HTMLSelectElement;
    expect(select.value).toBe("openai/gpt-oss-140b");
    expect([...select.options].map((o) => o.value)).toEqual(view.rows[0]?.models);
    expect(screen.getByTestId("row-note")).toHaveTextContent(
      "Groq no longer offers openai/gpt-oss-120b",
    );
    fireEvent.change(select, { target: { value: "moonshotai/kimi-k3" } });
    expect(setRowModel).toHaveBeenCalledWith("r1", "moonshotai/kimi-k3");
    expect(
      ((await screen.findByTestId("row-model")) as HTMLSelectElement).value,
    ).toBe("moonshotai/kimi-k3");
  });

  it("never offers a model name written in the app in the add row", async () => {
    render(<ModelListCard />);
    const model = (await screen.findByTestId("add-model")) as HTMLInputElement;
    expect(model.value).toBe("");
    expect(model.placeholder).toBe("Best current model (from the live list)");
  });
});
