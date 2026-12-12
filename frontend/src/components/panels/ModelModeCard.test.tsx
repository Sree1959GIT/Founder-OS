import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { SettingsView } from "@/lib/api";

// B1e item 5 (founder, 12 Dec): "switch to local" stuck until a restart. Settings now has Local only / Cloud only,
// applied at once, and the header reads the model in use again straight away.
const base = { cloud_allowed: true, model_mode: "local", cloud_possible: true } as unknown as SettingsView;
const setModelMode = vi.fn(async (mode: "local" | "cloud") => ({ ...base, model_mode: mode }) as SettingsView);
vi.mock("@/lib/api", () => ({ setModelMode: (mode: "local" | "cloud") => setModelMode(mode) }));

const { ModelModeCard } = await import("@/components/panels/ModelModeCard");

describe("Model in use (B1e item 5)", () => {
  it("Cloud only applies at once and refreshes the header", async () => {
    const applied = vi.fn();
    const refresh = vi.fn();
    window.addEventListener("founderos:health", refresh);
    render(<ModelModeCard view={base} onApplied={applied} />);
    expect(screen.getByTestId("model-mode-local")).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByTestId("model-mode-cloud"));
    await waitFor(() => expect(applied).toHaveBeenCalledWith(expect.objectContaining({ model_mode: "cloud" })));
    expect(setModelMode).toHaveBeenCalledWith("cloud");
    expect(refresh).toHaveBeenCalled();
    window.removeEventListener("founderos:health", refresh);
  });

  it("Cloud only is greyed out with no usable key, and says where a key is added", () => {
    render(<ModelModeCard view={{ ...base, cloud_possible: false }} onApplied={vi.fn()} />);
    expect(screen.getByTestId("model-mode-cloud")).toBeDisabled();
    expect(screen.getByTestId("model-mode-needs-key")).toHaveTextContent("key");
  });
});
