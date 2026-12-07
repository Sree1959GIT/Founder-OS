import { describe, expect, it } from "vitest";
import { answerCard, inMeeting } from "@/lib/workspace";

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

describe("F118 the card rule: voice on versus typed", () => {
  const agreed = { run_id: "r1", go_to: "boardroom", seats: [] };
  const seated = { run_id: "r2", seats: ["financial_analyst"] };
  it("with the voice on, a meeting run gets no answer card (its agents present it at the table)", () => {
    expect(answerCard(agreed, true)).toBe(false);
    expect(answerCard(seated, true)).toBe(false);
  });
  it("typed with the voice off, a meeting run keeps its card; a run on Home always does", () => {
    expect(answerCard(agreed, false)).toBe(true);
    expect(answerCard(seated, false)).toBe(true);
    expect(answerCard({ run_id: "r3", seats: null }, true)).toBe(true);
  });
});
