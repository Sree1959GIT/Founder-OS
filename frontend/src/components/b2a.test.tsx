/** B2a (design part 6): seats, cards and captions name an agent by first name and role; the Advisor's seat still
 * reads "Advisor". */
import { describe, expect, it } from "vitest";

import { labelOf, memberOf } from "@/components/boardroom/faces";

describe("B2a: agent first names", () => {
  it("names a seat by first name and role", () => {
    expect(labelOf("financial_analyst")).toBe("George · Financial Analyst");
    expect(labelOf("devils_advocate", "Devil's Advocate")).toBe("Victor · Devil's Advocate");
    expect(labelOf("prioritiser")).toBe("Sarah · Prioritiser");
  });

  it("keeps the Advisor's seat as Advisor and leaves an agent with no first name as it is", () => {
    expect(labelOf("advisor")).toBe("Advisor");
    expect(labelOf("planner")).toBe("Planner");
    expect(memberOf("advisor").first).toBeUndefined();
  });

  it("never names an agent twice when the label already carries the first name", () => {
    expect(labelOf("market_scout", "Leo · Market Scout")).toBe("Leo · Market Scout");
  });

  it("has the agreed name for every agent", () => {
    const names = ["financial_analyst", "market_scout", "librarian", "people_ops", "revenue_customer", "regulatory_tax",
      "prioritiser", "perspective_lens", "devils_advocate", "memo_writer"].map((t) => memberOf(t).first);
    expect(names).toEqual(["George", "Leo", "Emma", "Priya", "Ravi", "Arjun", "Sarah", "Isabel", "Victor", "Alice"]);
  });
});
