import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BoardroomStage } from "@/components/boardroom/Boardroom";
import { FULL_ROSTER } from "@/lib/boardroom";
import { TopBar } from "@/components/layout/TopBar";
import { AgentVoices, YouCard } from "@/components/panels/YouCard";
import type { RunView } from "@/lib/workspace";

/** M7g-1, "the meeting comes alive": the LIVE bar (Join in, the face strip, the speaker's name), Settings → You and
 * Look & voice, F35 (no workspace chip). */

const api = vi.hoisted(() => ({
  fetchProfile: vi.fn(async () => ({ first_name: "Sreedhar", say_as: "Shreedhar", spoken: "Shreedhar", asked: true, introduced: [] })),
  putProfile: vi.fn(async (u: { first_name?: string; say_as?: string }) => ({
    first_name: u.first_name ?? "",
    say_as: u.say_as ?? "",
    spoken: u.say_as || u.first_name || "",
    asked: true,
    introduced: [],
  })),
  fetchOpening: vi.fn(async () => ({ text: "Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?", ask_name: false })),
  fetchVoices: vi.fn(async () => ({
    voices: [
      { speaker: "advisor", name: "Advisor", voice: "af_heart", accent: "US, female", sample: "Hello." },
      { speaker: "market_scout", name: "Market Scout", voice: "am_fenrir", accent: "US, male", sample: "Hi." },
      { speaker: "planner", name: "Planner", voice: "am_liam", accent: "US, male", sample: "Hi." },
    ],
  })),
  playSample: vi.fn(async () => undefined),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), ...api }));

const agents = {
  a0: { id: "a0", type: "market_scout", name: "Market Scout", status: "thinking", is_cloud: false, provider: "ollama", startedAt: "2026-12-02T10:00:00Z" },
  a1: { id: "a1", type: "devils_advocate", name: "Devil's Advocate", status: "thinking", is_cloud: false, provider: "ollama", startedAt: "2026-12-02T10:01:00Z" },
};
const run = { id: "r1", message: "Should we open a Dubai office?", status: "running", order: ["a0", "a1"], agents, proposedTeam: [], answer: "", turns: [] } as unknown as RunView;
let current: RunView | null = run;
let recordSeats: string[] | null = null; // B1b: the situation record's seats, when a test sets them

const voice = {
  voice: "speaking",
  on: true,
  mode: "duplex",
  talkingTo: null,
  talkTo: vi.fn(),
  hush: vi.fn(),
  skip: vi.fn(),
  joinIn: vi.fn(),
  skipIntro: vi.fn(),
  meetTeam: vi.fn(),
  introLeft: [] as string[],
  continueIntros: vi.fn(),
  sendText: vi.fn(() => false),
  greet: vi.fn(),
  speaker: { id: "market_scout", name: "Market Scout" },
  introTeam: [] as string[],
  joined: [] as string[],
  introducing: false,
  note: "",
  muted: false,
  toggleMute: vi.fn(),
  disconnect: vi.fn(),
  saying: "I'll see who else is out there.",
  heard: "",
  lastHeard: "",
  missed: false,
  unsure: "",
  error: null,
  turn: null,
  barge: null,
};
vi.mock("@/lib/voiceContext", async (orig) => ({ ...(await orig<typeof import("@/lib/voiceContext")>()), useVoice: () => voice }));
vi.mock("@/lib/workspace", async (orig) => ({
  ...(await orig<typeof import("@/lib/workspace")>()),
  // §11.15: in a meeting the seats are the floor's roster (the team at work here); none open: null.
  useWorkspace: () => ({ state: { turns: [], runs: current ? { r1: current } : {}, sending: false, seats: recordSeats ?? ((r: { order: string[]; agents: Record<string, { type: string }> } | null) => (r ? r.order.map((id) => r.agents[id]?.type ?? id) : null))(current) }, send: vi.fn(), currentRun: current, decisionRun: null }),
}));

beforeEach(() => {
  current = run;
  Object.assign(voice, { voice: "speaking", on: true, speaker: { id: "market_scout", name: "Market Scout" }, introducing: false, introTeam: [], joined: [] });
  vi.clearAllMocks();
});

describe("the LIVE bar", () => {
  it("shows the team's faces with the speaker highlighted, and names the speaker in the caption", () => {
    render(<BoardroomStage>{null}</BoardroomStage>);
    const bar = screen.getByTestId("caption-bar");
    const strip = within(bar).getByTestId("face-strip");
    expect(within(strip).getAllByRole("listitem")).toHaveLength(3); // the Advisor and the team
    expect(strip.querySelector("[data-speaking=true]")).toHaveAttribute("title", "Leo · Market Scout is speaking"); // B2a: first name and role
    expect(within(bar).getByTestId("caption-speaker")).toHaveTextContent("Market Scout:");
    // The Speaking tag sits under the speaker's own face.
    const tag = within(screen.getByTestId("boardroom-table")).getByTestId("speaking-tag");
    expect(tag.closest("[data-testid=seat]")).toHaveAttribute("data-type", "market_scout");
  });

  it("✋ Join in asks for the floor; it never stops the team", () => {
    render(<BoardroomStage>{null}</BoardroomStage>);
    fireEvent.click(screen.getByTestId("join-in"));
    expect(voice.joinIn).toHaveBeenCalledTimes(1);
    expect(voice.hush).not.toHaveBeenCalled();
    expect(voice.disconnect).not.toHaveBeenCalled();
  });

  it("while the team is introduced: only the faces that joined sit at the table, and Skip intro", () => {
    // B1b (design part 3): the seats are the record's, carried by the first line of each introduction
    Object.assign(voice, { introducing: true, introTeam: ["market_scout", "devils_advocate"], joined: ["market_scout"] });
    recordSeats = ["market_scout"];
    render(<BoardroomStage>{null}</BoardroomStage>);
    recordSeats = null;
    const table = screen.getByTestId("boardroom-table");
    expect(within(table).getAllByTestId("seat").map((s) => s.getAttribute("data-type"))).toEqual(["advisor", "market_scout"]);
    fireEvent.click(screen.getByTestId("skip-intro"));
    expect(voice.skipIntro).toHaveBeenCalled();
    expect(screen.queryByTestId("meet-team-again")).not.toBeInTheDocument();
  });

  it("nothing open: the full roster at the table (§11.15), the opening by name, and the greeting asked for", async () => {
    current = null;
    Object.assign(voice, { voice: "listening", saying: "", speaker: { id: "advisor", name: "Advisor" } });
    render(<BoardroomStage>{null}</BoardroomStage>);
    expect(within(screen.getByTestId("boardroom-table")).getAllByTestId("seat")).toHaveLength(1 + FULL_ROSTER.length);
    await waitFor(() => expect(screen.getByTestId("caption-bar")).toHaveTextContent("Good afternoon, Sreedhar."));
    expect(api.fetchOpening).toHaveBeenCalledWith(new Date().getHours(), "boardroom");
    expect(voice.greet).toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("meet-team-again"));
    expect(voice.meetTeam).toHaveBeenCalled();
  });
});

describe("F35", () => {
  it("the top bar has no workspace chip", () => {
    render(<TopBar health={{ kind: "ready", data: { status: "ok", version: "0", workspace_id: "default", currency: "USD", checked_at: "", dependencies: [] } }} route={{ view: "workspace", path: "boardroom" } as never} />);
    expect(screen.queryByText("Workspace default")).not.toBeInTheDocument();
    expect(screen.queryByText("default")).not.toBeInTheDocument();
  });
});

describe("Settings → You and Look & voice", () => {
  it("saves the name and how to say it, and plays it in the Advisor's voice", async () => {
    render(<YouCard />);
    const name = await screen.findByTestId("you-name");
    await waitFor(() => expect(name).toHaveValue("Sreedhar"));
    fireEvent.change(screen.getByTestId("you-say-as"), { target: { value: "Shree-dhar" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    });
    expect(api.putProfile).toHaveBeenCalledWith({ first_name: "Sreedhar", say_as: "Shree-dhar" });
    await act(async () => {
      fireEvent.click(screen.getByTestId("you-play"));
    });
    expect(api.playSample).toHaveBeenCalledWith("advisor", "Hello, Shree-dhar.");
  });

  it("lists each advisor with a Play sample in its own voice", async () => {
    render(<AgentVoices />);
    const rows = await screen.findAllByTestId("agent-voice");
    expect(rows.map((r) => r.textContent)).toEqual([expect.stringContaining("Advisor"), expect.stringContaining("Market Scout")]);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Play Market Scout's voice" }));
    });
    expect(api.playSample).toHaveBeenCalledWith("market_scout");
  });
});
