import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { SettingsView } from "@/lib/api";

// B3-fix2 item 23 (15 Dec): CLOUD_MONTHLY_CAP_USD=30 in .env changed nothing; the cap saved in Settings (25) won
// silently. A value saved in Settings that overrides .env now says so.
const view: SettingsView = {
  cloud_allowed: false,
  deep_provider: "groq",
  agent_models: {},
  cloud_monthly_cap_usd: 25,
  team_approval: "cloud_only",
  max_local_agents: 2,
  max_cloud_agents: 4,
  providers: [{ name: "ollama", configured: true }],
  agents: [],
  spend: { spent_usd: 25.06 },
  privacy_note: "Local first.",
  overrides: { cloud_monthly_cap_usd: 30 },
};

vi.mock("@/lib/api", () => ({
  fetchModelList: vi.fn(async () => ({
    rows: [],
    local: { provider: "Local", model: "qwen3:8b", title: "Qwen on our server", status: "ready", status_text: "Ready" },
    mode: "fallback",
    local_only: true,
    secret_ready: true,
    secret_problem: null,
    providers: [],
  })),
  fetchProfile: vi.fn(async () => ({ first_name: "", say_as: "", spoken: "", asked: false, introduced: [] })),
  fetchVoices: vi.fn(async () => ({ voices: [] })),
  fetchSettings: vi.fn(async () => view),
  putSettings: vi.fn(async () => view),
  fetchAIModel: vi.fn(async () => ({
    in_use: { preset: "qwen_local", label: "Qwen", model: "qwen3:8b", verified: false, local: true },
    saved: null,
    cloud_paused: false,
    secret_ready: true,
    secret_problem: null,
    test_timeout_s: 15,
    presets: [],
  })),
}));

const { SettingsPanel } = await import("@/components/panels/SettingsPanel");

describe("B3-fix2 item 23: Settings names what overrides .env", () => {
  it("shows 'set in Settings (overrides .env: 30)' under the cap, and nothing under values .env still sets", async () => {
    render(<SettingsPanel />);
    const note = await screen.findByTestId("override-cloud_monthly_cap_usd");
    expect(note.textContent).toBe("set in Settings (overrides .env: 30)");
    expect(screen.queryByTestId("override-max_local_agents")).not.toBeInTheDocument();
    expect(screen.queryByTestId("override-team_approval")).not.toBeInTheDocument();
  });
});
