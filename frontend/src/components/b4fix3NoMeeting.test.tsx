import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { NoMeeting } from "@/components/boardroom/Boardroom";

/** B4-fix3 F34 (31 Dec): the Workspace with no meeting open says so and offers the last open discussion. */

const openThread = vi.fn();
const byVoice = vi.fn(() => false);
let threads: { id: string; title: string; status: string }[] = [];
vi.mock("@/hooks/useThreads", () => ({ useThreads: () => threads }));
vi.mock("@/lib/audioUnlock", () => ({ unlockAudio: vi.fn() }));
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  useWorkspace: () => ({ openThread, dispatch: vi.fn() }),
}));
vi.mock("@/lib/voiceContext", async (orig) => ({
  ...(await orig<typeof import("@/lib/voiceContext")>()),
  useVoice: () => ({ kept: null, openThread: byVoice }),
}));
afterEach(cleanup);

it("offers the last open discussion and opens it by its id", () => {
  threads = [
    { id: "thr_done", title: "Price rise", status: "decided" },
    { id: "thr_dubai", title: "Dubai office", status: "kept" },
  ];
  render(<NoMeeting />);
  expect(screen.getByTestId("no-meeting")).toHaveTextContent("No meeting open. Continue Dubai office?");
  fireEvent.click(screen.getByTestId("continue-last"));
  expect(openThread).toHaveBeenCalledWith("thr_dubai", "Dubai office");
  expect(screen.getByTestId("continue-last")).toBeDisabled(); // one click opens it once
});

it("with nothing open, points to Home", () => {
  threads = [];
  render(<NoMeeting />);
  expect(screen.queryByTestId("continue-last")).toBeNull();
  expect(screen.getByRole("link", { name: "Go to Home" })).toHaveAttribute("href", "#/");
});
