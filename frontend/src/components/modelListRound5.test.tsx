import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ModelAddResult, ModelListView } from "@/lib/api";

/** Fix round 5 (founder test on 9031bec, 8 Dec evening): F139 and F140 in Settings → AI model. Fake keys only. */

const SHAPES = [
  { prefix: "sk-ant-", preset: "claude" },
  { prefix: "sk-or-", preset: "openrouter" },
  { prefix: "gsk_", preset: "groq" },
  { prefix: "AQ.", preset: "gemini" },
  { prefix: "AIza", preset: "gemini" },
  { prefix: "sk-", preset: "openai" },
];

function provider(id: string, label: string, models: string[] = []) {
  return { id, label, custom_base_url: id === "custom", key_hint: "", models };
}

const empty: ModelListView = {
  rows: [],
  local: {
    provider: "Local",
    model: "qwen3:8b",
    title: "Qwen on our server",
    status: "ready",
    status_text: "Ready",
  },
  mode: "fallback",
  local_only: true,
  secret_ready: true,
  secret_problem: null,
  providers: [
    provider("groq", "Groq", ["llama-3.3-70b"]),
    provider("gemini", "Gemini", ["gemini-3.8-flash"]),
    provider("openrouter", "OpenRouter"),
    provider("openai", "OpenAI", ["gpt-6-mini"]),
    provider("claude", "Anthropic", ["claude-sonnet-5-5"]),
    provider("custom", "Other OpenAI-compatible"),
  ],
  key_shapes: SHAPES,
};

const addModel = vi.fn<(body: unknown) => Promise<ModelAddResult>>();
vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => empty),
  addModel: (body: unknown) => addModel(body),
  orderModels: vi.fn(),
  setModelEnabled: vi.fn(),
  deleteModel: vi.fn(),
  setModelOptions: vi.fn(),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");
const { providerOfKey } = await import("@/lib/modelKeys");

describe("fix round 5: Settings → AI model", () => {
  it("F139: the key's prefix names the provider, most specific first", () => {
    expect(providerOfKey(SHAPES, "gsk_FAKE")).toBe("groq");
    expect(providerOfKey(SHAPES, "AIzaFAKE")).toBe("gemini");
    expect(providerOfKey(SHAPES, "sk-or-FAKE")).toBe("openrouter");
    expect(providerOfKey(SHAPES, "sk-ant-FAKE")).toBe("claude");
    expect(providerOfKey(SHAPES, "sk-FAKE")).toBe("openai");
    expect(providerOfKey(SHAPES, "something-else")).toBeNull();
  });

  it("F139: a Gemini key pasted with Provider = Groq switches to Gemini, picks its best model, and says so", async () => {
    render(<ModelListCard />);
    const select = (await screen.findByTestId(
      "add-provider",
    )) as HTMLSelectElement;
    expect(select.value).toBe("groq");
    fireEvent.change(screen.getByTestId("add-key"), {
      target: { value: "AIzaFAKE-not-a-real-key-0000" },
    });
    expect(select.value).toBe("gemini");
    expect((screen.getByTestId("add-model") as HTMLInputElement).value).toBe(
      "gemini-3.8-flash",
    );
    expect(screen.getByTestId("key-switched")).toHaveTextContent(
      "This looks like a Gemini key, so I've switched to Gemini",
    );
  });

  it("F139: Other OpenAI-compatible keeps its choice for an sk- key", async () => {
    render(<ModelListCard />);
    const select = (await screen.findByTestId(
      "add-provider",
    )) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "custom" } });
    fireEvent.change(screen.getByTestId("add-key"), {
      target: { value: "sk-FAKE-0000" },
    });
    expect(select.value).toBe("custom");
    expect(screen.queryByTestId("key-switched")).not.toBeInTheDocument();
  });

  it("F140: a key added while the provider is busy shows as Not checked yet, not as an error", async () => {
    addModel.mockResolvedValueOnce({
      ok: true,
      code: "pending",
      message:
        "Gemini · gemini-3.8-flash · saved. Gemini is busy right now, so the key is not checked yet.",
      view: {
        ...empty,
        local_only: false,
        rows: [
          {
            id: "r1",
            preset: "gemini",
            provider: "Gemini",
            model: "gemini-3.8-flash",
            key: "•••000",
            enabled: true,
            status: "pending",
            status_text: "Not checked yet: provider busy, will retry",
            cooling_until: null,
            price_known: true,
          },
        ],
      },
    });
    render(<ModelListCard />);
    fireEvent.change(await screen.findByTestId("add-key"), {
      target: { value: "AIzaFAKE-0000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByTestId("model-added")).toHaveTextContent("saved");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByTestId("model-status")).toHaveTextContent(
      "Not checked yet: provider busy, will retry",
    );
  });
});
