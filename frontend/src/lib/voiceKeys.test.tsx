import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { VoiceProvider } from "@/lib/voiceContext";

/** Founder F40: outside the Boardroom, Space scrolls the page and never touches the microphone. */
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({ state: { sessionId: null, quiet: false }, spoken: vi.fn() }),
}));

function press(): KeyboardEvent {
  const event = new KeyboardEvent("keydown", { code: "Space", key: " ", bubbles: true, cancelable: true });
  document.body.dispatchEvent(event);
  return event;
}

describe("F40 Space outside the Boardroom", () => {
  it("is left to the page (it scrolls) and never asks for the mic", () => {
    const getUserMedia = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", { value: { getUserMedia }, configurable: true });
    render(
      <VoiceProvider>
        <article>A memo page</article>
      </VoiceProvider>,
    );
    expect(press().defaultPrevented).toBe(false);
    expect(getUserMedia).not.toHaveBeenCalled();
  });

  it("in the Boardroom it is taken for the voice", () => {
    render(
      <VoiceProvider>
        <main data-voice-keys="">The Boardroom</main>
      </VoiceProvider>,
    );
    expect(press().defaultPrevented).toBe(true);
  });
});
