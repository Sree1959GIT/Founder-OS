import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { PrivacyBadge } from "@/components/PrivacyBadge";
import { KeyChip } from "@/components/welcome/Welcome";
import type { HealthResponse } from "@/lib/api";

/** Fix round 5 (founder test on 9031bec, 8 Dec evening). */

function health(info: Record<string, unknown>): {
  kind: "ready";
  data: HealthResponse;
} {
  return {
    kind: "ready",
    data: {
      status: "ok",
      version: "0.1.0",
      workspace_id: "default",
      currency: "USD",
      checked_at: "2026-12-08T18:00:00Z",
      dependencies: [
        { name: "cloud", state: "ok", detail: "", required: false, info },
      ],
    },
  };
}

describe("F142: Local only only when the switch is on or no cloud row is usable", () => {
  it("names the cloud row in use", () => {
    const h = health({
      cloud_allowed: true,
      cloud_usable: true,
      ai_model: { text: "Groq · llama-3.3-70b" },
    });
    render(<PrivacyBadge health={h} />);
    render(<KeyChip health={h} />);
    expect(screen.getByTestId("privacy-cloud")).toHaveTextContent(
      "Cloud: Groq · llama-3.3-70b",
    );
    expect(screen.getByTestId("key-chip")).toHaveTextContent(
      "Key verified · Groq · llama-3.3-70b",
    );
  });

  it("while the cloud rows are only cooling, names the model in use, never Local only", () => {
    const h = health({
      cloud_allowed: true,
      cloud_usable: true,
      ai_model: { text: "Qwen for now · Groq back at 14:05", cooling: true },
    });
    render(<PrivacyBadge health={h} />);
    render(<KeyChip health={h} />);
    expect(screen.getByTestId("privacy-cloud")).toHaveTextContent(
      "Qwen for now · Groq back at 14:05",
    );
    expect(screen.getByTestId("key-chip")).toHaveTextContent(
      "Qwen for now · Groq back at 14:05",
    );
    expect(screen.queryByText(/Local only/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Private · Qwen on our server/),
    ).not.toBeInTheDocument();
  });
});
