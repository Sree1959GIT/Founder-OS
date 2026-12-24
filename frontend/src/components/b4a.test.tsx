import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrivacyBadge } from "@/components/PrivacyBadge";
import { KeyChip } from "@/components/welcome/Welcome";
import type { HealthResponse } from "@/lib/api";
import type { HealthState } from "@/hooks/useHealth";

/** B4a (design 4.2): with Strata the badge names the local model, or says plainly what it is waiting for. */

type Local = NonNullable<HealthResponse["local_model"]>;

const health = (local: Partial<Local> | null, cloudAllowed = false): HealthState =>
  ({
    kind: "ready",
    data: {
      dependencies: [{ name: "cloud", state: "not_configured", detail: "", required: false, info: { cloud_allowed: cloudAllowed, cloud_usable: cloudAllowed } }],
      local_model: local && { provider: "strata", model: "qwen4-35b-a3b-ud-q4_k_xl", label: "Qwen4", detail: "", ...local },
    },
  }) as unknown as HealthState;

describe("B4a: the local model's badge", () => {
  it.each([
    ["warming_up", "Local · warming up"],
    ["ready", "Local · Qwen4"],
    ["slow", "Local · Qwen4 · slow"],
    ["off", "Local · model off"],
  ] as const)("says in words that it is %s", (state, text) => {
    render(<PrivacyBadge health={health({ state, text })} />);
    const badge = screen.getByTestId("local-model");
    expect(badge).toHaveTextContent(text);
    expect(badge).toHaveAttribute("data-state", state);
  });

  it("keeps the old badge without Strata", () => {
    render(<PrivacyBadge health={health(null)} />);
    expect(screen.queryByTestId("local-model")).toBeNull();
  });

  it("names it on the cloud badge too, when the cloud may be asked", () => {
    render(<PrivacyBadge health={health({ state: "ready", text: "Local · Qwen4" }, true)} />);
    expect(screen.getByTestId("privacy-cloud")).toHaveTextContent("Local · Qwen4 · cloud on approval");
  });

  it("says in words that no chat model answers (B4b, basic mode)", () => {
    const state = health(null) as Extract<HealthState, { kind: "ready" }>;
    render(<PrivacyBadge health={{ ...state, data: { ...state.data, mode: "Basic mode · no chat model" } }} />);
    expect(screen.getByTestId("basic-mode")).toHaveTextContent("Basic mode · no chat model");
  });

  it("shows it on the Welcome page", () => {
    render(<KeyChip health={health({ state: "warming_up", text: "Local · warming up" })} />);
    expect(screen.getByText(/Private · Local · warming up/)).toBeInTheDocument();
  });
});
