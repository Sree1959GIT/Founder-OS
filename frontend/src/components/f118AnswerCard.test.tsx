import { describe, expect, it } from "vitest";
import { inMeeting } from "@/lib/workspace";

// F118 (founder test 7 Dec): during a meeting the agreed team's run is presented at the table, so the conversation
// shows no "Advisor answer" card (with its [decisions/…md] tag) for it.
describe("F118 no Advisor answer card during a meeting", () => {
  it("a run that moves to the boardroom, or starts while the table is seated, is a meeting run", () => {
    expect(inMeeting({ run_id: "r1", go_to: "boardroom", seats: [] })).toBe(true);
    expect(inMeeting({ run_id: "r2", seats: ["financial_analyst", "market_scout"] })).toBe(true);
  });

  it("a run on Home keeps its answer card", () => {
    expect(inMeeting({ run_id: "r3", seats: null })).toBe(false);
    expect(inMeeting({ run_id: "r4" })).toBe(false);
    expect(inMeeting({ run_id: "r5", go_to: null, seats: [] })).toBe(false);
  });
});
