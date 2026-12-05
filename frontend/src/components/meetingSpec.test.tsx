import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CharterCard } from "@/components/boardroom/Boardroom";
import { VoiceClient, type Charter } from "@/lib/voice";

/** MEETING_SPEC §2: the charter on screen, and the Quick/Thorough depth sent to the backend. */

const charter: Charter = {
  objective: "Should we open an office in Dubai?",
  decision_type: "one-way door",
  done_when: "the options with their cost and runway effect, a recommendation, and your decision, or we park it",
  time_box: "Quick, about 5 minutes of talk",
  depth: "quick",
  constraints: ["Keep 12 months of runway"],
};

describe("meeting charter", () => {
  it("shows the objective, the door, done when, the time box as a guide, and the goals", () => {
    render(<CharterCard charter={charter} />);
    expect(screen.getByTestId("charter-objective").textContent).toBe("Should we open an office in Dubai?");
    const card = screen.getByTestId("charter");
    expect(card.textContent).toContain("one-way door");
    expect(card.textContent).toContain("a guide, never a limit");
    expect(card.textContent).toContain("Keep 12 months of runway");
  });

  it("hides the goals row when there are none", () => {
    render(<CharterCard charter={{ ...charter, constraints: [] }} />);
    expect(screen.getByTestId("charter").textContent).not.toContain("Goals and limits");
  });
});

describe("voice client", () => {
  it("hands the meeting's charter to its handler and sends the depth", () => {
    const onMeeting = vi.fn();
    const client = new VoiceClient({ onMeeting } as never);
    const sent: unknown[] = [];
    (client as unknown as { control: (m: unknown) => void }).control = (m: unknown) => sent.push(m);
    client.setDepth("thorough");
    expect(sent).toEqual([{ type: "depth", depth: "thorough" }]);
    (client as unknown as { message: (m: Record<string, unknown>) => void }).message({ type: "meeting", charter });
    expect(onMeeting).toHaveBeenCalledWith(charter);
  });
});
