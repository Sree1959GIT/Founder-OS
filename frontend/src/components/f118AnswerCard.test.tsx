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

// F118 again (founder test 7 Dec on 34e7e41, live path): a spoken turn during the meeting whose outcome carries no
// seats (a restarted meeting, a turn mid-agenda) still gets no card: the table is seated, or this is the boardroom.
describe("F118 the live path: the table already seated", () => {
  it("with the voice on, a run started while the table is seated gets no card, even without seats in the outcome", () => {
    expect(answerCard({ run_id: "r6", started_run: true }, true, ["financial_analyst", "market_scout"])).toBe(false);
    expect(answerCard({ run_id: "r7", started_run: true }, true, null, true)).toBe(false);
  });
  it("on Home with nobody seated the card stays; typed, it always stays", () => {
    expect(answerCard({ run_id: "r8", started_run: true }, true, null, false)).toBe(true);
    expect(answerCard({ run_id: "r9", started_run: true }, false, ["financial_analyst"], true)).toBe(true);
  });
});
