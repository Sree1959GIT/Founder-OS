import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SystemStatus } from "@/components/HealthBadge";
import { ModelNotice } from "@/components/ModelNotice";
import type { HealthState } from "@/hooks/useHealth";

const state = (data: Record<string, unknown>) => ({ kind: "ready", data: { dependencies: [], ...data } }) as unknown as HealthState;

/** B4-fix1 F2, F3, F8 (the founder's Windows test, 25-27 Dec). */
describe("what to do about Strata is said in the app", () => {
  it("shows the notice, and closes it until there is another one", () => {
    const start = { kind: "start_strata", text: "The voice models are ready. Now start Strata." };
    const { rerender } = render(<ModelNotice health={state({ notice: start })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Now start Strata");
    fireEvent.click(screen.getByLabelText("Close this notice"));
    expect(screen.queryByRole("status")).toBeNull();
    rerender(<ModelNotice health={state({ notice: { kind: "restart_strata", text: "Voice will be slow." } })} />);
    expect(screen.getByRole("status")).toHaveTextContent("Voice will be slow");
    rerender(<ModelNotice health={state({ notice: null })} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("the system pill says that there is no chat model", () => {
    render(<SystemStatus health={state({ mode: "Basic mode · no chat model" })} />);
    expect(screen.getByTestId("system-status")).toHaveTextContent("No chat model");
  });

  it("B4-fix3 F29: the system pill says that the graphics memory is nearly full", () => {
    render(<SystemStatus health={state({ gpu_warning: "Graphics memory nearly full; restart FounderOS" })} />);
    expect(screen.getByTestId("system-status")).toHaveTextContent("Graphics memory nearly full; restart FounderOS");
  });

  it("B4-fix6 F49: it gives the backend's advice, which blames the program whose memory grew", () => {
    const advice = "Graphics memory nearly full; close other apps that use the graphics card";
    render(<SystemStatus health={state({ gpu_warning: advice })} />);
    expect(screen.getByTestId("system-status")).toHaveTextContent(advice);
    expect(screen.getByTestId("system-status")).not.toHaveTextContent("restart FounderOS");
  });
});
