import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { DecisionFrame } from "@/lib/api";
import { proposedFrame, runsAfter } from "@/lib/proposal";
import { initialState, reducer, type RunView } from "@/lib/workspace";

/** Fix round 3 for M7g-2b (founder test 8 Dec on 8bf629b): F133 and F118. Fakes only. */

const options = [{ name: "Travel-led pilot" }, { name: "One remote rep" }, { name: "Free-zone desk" }];
const meetingFrame = { subject: "Dubai office", options, default_option: "Travel-led pilot" } as unknown as DecisionFrame;

const run = (id: string, startedAt: string, extra: Record<string, unknown> = {}) =>
  ({ id, startedAt, frame: null, result: null, ...extra }) as unknown as RunView;

describe("F133: one leading option on every screen", () => {
  it("the memo written at the close marks the meeting's option, whatever a later memo picked", () => {
    const decision = run("r1", "2026-12-08T10:00:00Z", { frame: meetingFrame });
    // The memo run carries the meeting's settled frame (the backend marks it); a later turn's memo picked another.
    const memoRun = run("r2", "2026-12-08T10:05:00Z", {
      frame: { ...meetingFrame, settled: true },
      result: { memo: { chosen: "Travel-led pilot" } },
    });
    const turn = run("r3", "2026-12-08T10:06:00Z", { result: { memo: { chosen: "Free-zone desk" } } });
    const shown = proposedFrame(meetingFrame, runsAfter(decision, [decision, memoRun, turn]));
    // The options panel ("Leading"), the decision frame ("Proposed") and the answer card read this one frame.
    expect(shown.default_option).toBe("Travel-led pilot");
    expect(proposedFrame({ ...meetingFrame, settled: true }, [turn]).default_option).toBe("Travel-led pilot");
  });
});

describe("F118 (third time): the meeting run's card leaves the conversation", () => {
  it("a run given a card on Home loses it once it is the meeting's", () => {
    const withCard = { ...initialState, turns: [{ id: "advisor-r1", role: "advisor" as const, runId: "r1" }] };
    const after = reducer(withCard, { type: "uncard", runIds: ["r1"] });
    expect(after.turns).toHaveLength(0);
    expect(reducer(withCard, { type: "uncard", runIds: ["r9"] })).toBe(withCard);
  });
});

describe("MEETING_SPEC 11.46: drop an open decision", () => {
  afterEach(() => {
    window.localStorage.clear();
    window.location.hash = "";
    vi.unstubAllGlobals();
  });

  async function homeWithDubai() {
    const { reducer: r, initialState: start } = await import("@/lib/workspace");
    const { save } = await import("@/lib/persist");
    let s = r(start, { type: "session", id: "s1" });
    s = r(s, { type: "run", runId: "r1", message: "Should we open an office in Dubai?" });
    const r1 = s.runs.r1;
    if (!r1) throw new Error("no run");
    s = { ...s, runs: { ...s.runs, r1: { ...r1, decisionType: "new_office", status: "done" } } };
    save(s);
    const fetch = vi.fn().mockRejectedValue(new TypeError("offline"));
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("EventSource", undefined);
    const { default: App } = await import("@/App");
    render(<App />);
    await screen.findByTestId("open-decision");
    return fetch;
  }

  it("has Continue, Not now and Drop it; Drop it asks, then the decision is no longer offered", async () => {
    const fetch = await homeWithDubai();
    const card = screen.getByTestId("open-decision");
    expect(card).toHaveTextContent("Continue");
    expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Drop it" }));
    expect(screen.getByTestId("drop-ask")).toHaveTextContent("Drop the Dubai office decision? You can still find it in Decisions.");
    fireEvent.click(screen.getByRole("button", { name: "Yes, drop it" }));
    expect(screen.queryByTestId("open-decision")).not.toBeInTheDocument();
    expect(fetch.mock.calls.some(([url]) => String(url).includes("/api/conversation/s1/drop/r1"))).toBe(true);
    await vi.waitFor(() => expect(JSON.parse(window.localStorage.getItem("founderos.workspace.v1") ?? "{}").dropped).toEqual(["r1"]), {
      timeout: 3000,
    }); // kept after F5
  });

  it("Not now hides the card for this visit; No keeps it", async () => {
    await homeWithDubai();
    fireEvent.click(screen.getByRole("button", { name: "Drop it" }));
    fireEvent.click(screen.getByRole("button", { name: "No" }));
    expect(screen.getByTestId("open-decision")).toHaveTextContent("You have an open decision");
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.queryByTestId("open-decision")).not.toBeInTheDocument();
  });

  it("dropped by voice: the outcome drops it on screen too", () => {
    const s = reducer({ ...initialState, dropped: [] }, { type: "drop", runId: "r1" });
    expect(s.dropped).toEqual(["r1"]);
  });
});
