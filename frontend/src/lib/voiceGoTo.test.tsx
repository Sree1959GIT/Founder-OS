import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { VoiceClient } from "@/lib/voice";

// MEETING_SPEC §11.25 (F98, F100): no agent ever speaks on Home. The backend sends `go_to` before an introduction or an
// agent's line; the client also moves on its own when an agent's line arrives while Home is open.
function client() {
  const onSay = vi.fn();
  const c = new VoiceClient({ onSay } as never);
  const inner = c as unknown as { message: (m: Record<string, unknown>) => void; control: (m: unknown) => void };
  inner.control = () => undefined;
  return { inner, onSay };
}

describe("§11.25 the team is met in the boardroom", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("go_to boardroom moves the app from Home", () => {
    window.location.hash = "#/";
    client().inner.message({ type: "go_to", place: "boardroom" });
    expect(window.location.hash).toBe("#/boardroom");
  });

  it("an agent's line (or an introduction) arriving on Home moves to the boardroom first", () => {
    window.location.hash = "";
    client().inner.message({ type: "say", lane: "conversation", text: "Prioritiser here.", speaker: "prioritiser", name: "Prioritiser" });
    expect(window.location.hash).toBe("#/boardroom");
    window.location.hash = "#/";
    client().inner.message({ type: "say", lane: "conversation", text: "Let me bring in the team.", speaker: "advisor", name: "Advisor", intro: true });
    expect(window.location.hash).toBe("#/boardroom");
  });

  it("the Advisor's own lines stay on Home, and other pages are never changed", () => {
    window.location.hash = "#/";
    client().inner.message({ type: "say", lane: "conversation", text: "What's prompting this now?", speaker: "advisor", name: "Advisor" });
    expect(window.location.hash).toBe("#/");
    window.location.hash = "#/settings";
    client().inner.message({ type: "go_to", place: "boardroom" });
    expect(window.location.hash).toBe("#/settings");
  });
});

describe("§11.28 what was heard can be corrected", () => {
  it("shows the last heard turn with Correct it", async () => {
    vi.resetModules();
    vi.doMock("@/lib/voiceContext", () => ({ useVoice: () => ({ on: true, heard: "", lastHeard: "speed to Prioritiser" }) }));
    const { HeardLine } = await import("@/components/welcome/Welcome");
    const onCorrect = vi.fn();
    render(<HeardLine onCorrect={onCorrect} />);
    expect(screen.getByTestId("heard-line")).toHaveTextContent("Heard: “speed to Prioritiser”");
    screen.getByRole("button", { name: "Correct it" }).click();
    expect(onCorrect).toHaveBeenCalledWith("speed to Prioritiser");
    vi.doUnmock("@/lib/voiceContext");
  });
});
