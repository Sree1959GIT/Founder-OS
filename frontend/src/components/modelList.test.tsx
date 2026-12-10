import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ModelAddResult, ModelListView, ModelRowView } from "@/lib/api";

/** M7h-lite (founder, 8 Dec): Settings → AI model is a list of models tried in order, Local always last. */

function row(
  id: string,
  provider: string,
  model: string,
  extra: Partial<ModelRowView> = {},
): ModelRowView {
  return {
    id,
    preset: provider.toLowerCase(),
    provider,
    model,
    key: "•••" + id.slice(-3).padStart(3, "x"),
    enabled: true,
    status: "ready",
    status_text: "Ready",
    cooling_until: null,
    price_known: true,
    ...extra,
  };
}

function list(
  rows: ModelRowView[],
  extra: Partial<ModelListView> = {},
): ModelListView {
  return {
    rows,
    local: {
      provider: "Local",
      model: "qwen3:8b",
      title: "Qwen on our server",
      status: "ready",
      status_text: "Ready",
    },
    mode: "fallback",
    local_only: rows.length === 0,
    secret_ready: true,
    secret_problem: null,
    providers: [
      {
        id: "groq",
        label: "Groq",
        custom_base_url: false,
        key_hint: "console.groq.com",
        models: ["llama-3.3-70b"],
      },
      {
        id: "gemini",
        label: "Gemini",
        custom_base_url: false,
        key_hint: "",
        models: [],
      },
      {
        id: "custom",
        label: "Other OpenAI-compatible",
        custom_base_url: true,
        key_hint: "",
        models: [],
      },
    ],
    ...extra,
  };
}

let current: ModelListView = list([]);
const addModel = vi.fn<(body: unknown) => Promise<ModelAddResult>>();
const orderModels = vi.fn(async (ids: string[]) => {
  current = list(ids.flatMap((id) => current.rows.filter((r) => r.id === id)));
  return current;
});
const setModelEnabled = vi.fn(async (id: string, enabled: boolean) => {
  current = list(
    current.rows.map((r) =>
      r.id === id
        ? {
            ...r,
            enabled,
            status: enabled ? "ready" : "off",
            status_text: enabled ? "Ready" : "Off",
          }
        : r,
    ),
  );
  return current;
});
const deleteModel = vi.fn(async (id: string) => {
  current = list(current.rows.filter((r) => r.id !== id));
  return current;
});
const setModelOptions = vi.fn(
  async (options: { mode?: "fallback" | "share"; local_only?: boolean }) => {
    current = { ...current, ...options };
    return current;
  },
);

vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => current),
  addModel: (body: unknown) => addModel(body),
  orderModels: (ids: string[]) => orderModels(ids),
  setModelEnabled: (id: string, on: boolean) => setModelEnabled(id, on),
  deleteModel: (id: string) => deleteModel(id),
  setModelOptions: (o: { mode?: "fallback" | "share"; local_only?: boolean }) =>
    setModelOptions(o),
}));

const { ModelListCard } = await import("@/components/panels/ModelListCard");

const providers = () =>
  within(screen.getByTestId("model-table"))
    .getAllByTestId("model-row")
    .map((r) => r.textContent);

describe("M7h-lite: Settings → AI model", () => {
  beforeEach(() => {
    current = list([]);
    for (const fn of [
      addModel,
      orderModels,
      setModelEnabled,
      deleteModel,
      setModelOptions,
    ])
      fn.mockClear();
  });

  it("item 3: no keys means Local only, and Local is the last row with no key, never moved or deleted", async () => {
    render(<ModelListCard />);
    const local = await screen.findByTestId("model-row-local");
    expect(local).toHaveTextContent("Local");
    expect(local).toHaveTextContent("qwen3:8b");
    expect(local).toHaveTextContent("no key");
    expect(within(local).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByTestId("local-only")).toBeChecked();
  });

  it("item 1: Add tests the key; only a valid key is added, else one plain reason, and the key never stays", async () => {
    addModel.mockResolvedValueOnce({
      ok: false,
      code: "wrong_key",
      message: "Wrong key: Groq did not accept it.",
      view: list([]),
    });
    render(<ModelListCard />);
    const key = (await screen.findByTestId("add-key")) as HTMLInputElement;
    fireEvent.change(key, { target: { value: "gsk_wrong_0000000000" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Wrong key: Groq did not accept it.",
    );
    expect(key.value).toBe("");
    expect(screen.queryAllByTestId("model-row")).toHaveLength(0);

    const added = list([row("r1", "Groq", "llama-3.3-70b", { key: "•••f3c" })]);
    addModel.mockResolvedValueOnce({
      ok: true,
      code: "ok",
      message: "Groq · llama-3.3-70b · key verified",
      view: added,
    });
    fireEvent.change(key, { target: { value: "gsk_good_00000009f3c" } });
    fireEvent.change(screen.getByTestId("add-model"), {
      target: { value: "llama-3.3-70b" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(await screen.findByTestId("model-added")).toHaveTextContent(
      "key verified",
    );
    expect(addModel).toHaveBeenLastCalledWith({
      preset: "groq",
      model: "llama-3.3-70b",
      base_url: "",
      api_key: "gsk_good_00000009f3c",
    });
    expect(key.value).toBe("");
    expect(screen.getByTestId("model-table")).toHaveTextContent("•••f3c");
    expect(screen.getByTestId("model-table")).not.toHaveTextContent("gsk_good");
  });

  it("item 1: Other OpenAI-compatible asks for a base URL", async () => {
    render(<ModelListCard />);
    fireEvent.change(await screen.findByTestId("add-provider"), {
      target: { value: "custom" },
    });
    expect(screen.getByTestId("add-base-url")).toBeInTheDocument();
  });

  it("item 2: the table shows provider, model, last 3 of the key and the status, cooling with its time", async () => {
    const until = new Date(2026, 11, 8, 14, 5).getTime() / 1000;
    current = list([
      row("r1", "Groq", "llama", {
        status: "cooling",
        status_text: "Cooling until 14:05",
        cooling_until: until,
      }),
      row("r2", "Gemini", "flash", {
        status: "failed",
        status_text: "Key failed: the key was refused",
      }),
      row("r3", "OpenAI", "gpt", {
        enabled: false,
        status: "off",
        status_text: "Off",
      }),
    ]);
    render(<ModelListCard />);
    const statuses = (await screen.findAllByTestId("model-status")).map(
      (s) => s.textContent,
    );
    expect(statuses).toEqual([
      "Cooling until 14:05",
      "Key failed: the key was refused",
      "Off",
    ]);
  });

  it("item 2: reorder by up/down buttons and by drag; switch a row off; delete it", async () => {
    current = list([
      row("r1", "Groq", "llama"),
      row("r2", "Gemini", "flash"),
      row("r3", "OpenAI", "gpt"),
    ]);
    render(<ModelListCard />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Move Gemini flash up" }),
    );
    await waitFor(() =>
      expect(orderModels).toHaveBeenLastCalledWith(["r2", "r1", "r3"]),
    );
    expect(
      screen.getByRole("button", { name: "Move Gemini flash up" }),
    ).toBeDisabled(); // now the top row
    const rows = screen.getAllByTestId("model-row");
    const [first, , third] = rows;
    if (!first || !third) throw new Error("expected three rows");
    fireEvent.dragStart(third);
    fireEvent.drop(first);
    await waitFor(() =>
      expect(orderModels).toHaveBeenLastCalledWith(["r3", "r2", "r1"]),
    );
    expect(providers()[0]).toContain("OpenAI");
    fireEvent.click(screen.getByLabelText("Groq llama on"));
    await waitFor(() =>
      expect(setModelEnabled).toHaveBeenCalledWith("r1", false),
    );
    fireEvent.click(screen.getByRole("button", { name: "Delete Groq llama" }));
    await waitFor(() =>
      expect(screen.queryByText("llama")).not.toBeInTheDocument(),
    );
    expect(screen.getByTestId("model-row-local")).toBeInTheDocument(); // Local stays last
  });

  it("item 3: Local only and the mode (In order by default, or Share the load)", async () => {
    current = list([row("r1", "Groq", "llama"), row("r2", "Groq", "llama")]);
    render(<ModelListCard />);
    expect(await screen.findByTestId("mode-fallback")).toBeChecked();
    fireEvent.click(screen.getByTestId("mode-share"));
    await waitFor(() =>
      expect(setModelOptions).toHaveBeenCalledWith({ mode: "share" }),
    );
    fireEvent.click(screen.getByTestId("local-only"));
    await waitFor(() =>
      expect(setModelOptions).toHaveBeenCalledWith({ local_only: true }),
    );
  });
});
