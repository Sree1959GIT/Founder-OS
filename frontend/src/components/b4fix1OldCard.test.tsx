import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { newRun, useWorkspace, WorkspaceProvider } from "@/lib/workspace";

/** B4-fix1 F14 (founder, 26 Dec): on "Local customers are asking for a place to visit", a card "Proposed: Travel-led
 * pilot … The team is waiting for your approval" of the old Dubai thread appeared. Fakes only. */
describe("B4-fix1 F14: no card from another thread", () => {
  afterEach(() => {
    window.location.hash = "";
    vi.unstubAllGlobals();
  });

  async function said(outcome: Record<string, unknown>) {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    vi.stubGlobal("EventSource", undefined);
    const ref: { api?: ReturnType<typeof useWorkspace> } = {};
    function Probe() {
      ref.api = useWorkspace();
      return null;
    }
    render(
      <WorkspaceProvider>
        <Probe />
      </WorkspaceProvider>,
    );
    await act(async () => ref.api?.spoken("Local customers are asking for a place to visit", outcome as never));
    if (!ref.api) throw new Error("the workspace is not mounted");
    return ref.api.state;
  }

  it("a reply that names an old run shows the reply and no card, and the old run does not become the current one", async () => {
    const reply = "What kind of place do they have in mind?";
    const state = await said({ session_id: "s1", kind: "answerable_now", reply, run_id: "run_dubai", started_run: false });
    expect(state.turns.filter((t) => t.role === "advisor")).toHaveLength(0);
    expect(state.turns.some((t) => t.role === "lane" && t.text === reply)).toBe(true);
    expect(state.currentRunId).toBeNull();
  });

  it("a run this turn started keeps its card", async () => {
    const state = await said({ session_id: "s1", kind: "new_question", reply: "", run_id: "run_new", started_run: true });
    expect(state.turns.filter((t) => t.role === "advisor")).toHaveLength(1);
  });

  it("an old run is followed without a card when its meeting is open", () => {
    const old = { run_id: "r1", started_run: false };
    expect(newRun(old, false)).toBe("none");
    expect(newRun({ ...old, go_to: "boardroom" }, false)).toBe("follow");
    expect(newRun(old, false, true)).toBe("follow");
    expect(newRun({ run_id: "r2", started_run: true }, false)).toBe("card");
    expect(newRun({ run_id: "r2", started_run: true }, true)).toBe("none");
  });
});
