import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { Welcome } from "@/components/welcome/Welcome";
import type { HealthState } from "@/hooks/useHealth";
import { reducer, initialState, type RunView } from "@/lib/workspace";

/** M7g-2a, "the conversation": Home first (F45), the team agreed on Home, talk to one agent. */

const api = vi.hoisted(() => ({
  fetchOpening: vi.fn(async () => ({ text: "Good afternoon, Sreedhar. Would you like to meet the team, or shall we get started on a decision?", ask_name: false })),
  approveRun: vi.fn(async () => ({})),
  fetchKpis: vi.fn(async () => ({ kpis: [] })),
}));
vi.mock("@/lib/api", async (orig) => ({ ...(await orig<typeof import("@/lib/api")>()), ...api }));
vi.mock("@/hooks/useCatalog", async (orig) => ({ ...(await orig<typeof import("@/hooks/useCatalog")>()), useCatalog: () => null }));
vi.mock("@/components/canvas/Canvas", () => ({ KpiRow: () => null }));

const voice = { on: false, voice: "off", saying: "", error: null, talkTo: vi.fn(), greet: vi.fn(), talkingTo: null };
vi.mock("@/lib/voiceContext", async (orig) => ({ ...(await orig<typeof import("@/lib/voiceContext")>()), useVoice: () => voice }));
vi.mock("@/components/chat/VoiceControls", () => ({ MicButton: ({ label }: { label?: string }) => <button type="button">{label ?? "Mic"}</button> }));

const proposed: RunView = {
  id: "r1",
  message: "Should we open a small office in Dubai?",
  startedAt: "2026-12-02T16:00:00Z",
  status: "running",
  intent: "decision",
  decisionType: null,
  reversibility: null,
  needsApproval: true,
  awaitingApproval: true,
  agree: true,
  proposedTeam: [
    { id: "a1", type: "financial_analyst", name: "Financial Analyst", brief: "Numbers", provider: "ollama", model: "qwen3:8b", is_cloud: false },
    { id: "a2", type: "librarian", name: "Librarian", brief: "Notes", provider: "ollama", model: "qwen3:8b", is_cloud: false },
  ] as RunView["proposedTeam"],
  questions: [],
  frame: null,
  agents: {},
  order: [],
  artifacts: [],
  answer: "",
  result: null,
  verified: null,
  lastSeq: 0,
  progress: "",
};
const send = vi.fn();
let workspace = { state: { ...initialState, turns: [] as unknown[], runs: {} as Record<string, RunView>, currentRunId: null as string | null, talkingTo: null as string | null }, send, decisionRun: null };
vi.mock("@/lib/workspace", async (orig) => ({ ...(await orig<typeof import("@/lib/workspace")>()), useWorkspace: () => workspace }));

const health = { kind: "loading" } as unknown as HealthState;

beforeEach(() => {
  vi.clearAllMocks();
  window.location.hash = "#/";
  workspace = { state: { ...initialState, turns: [], runs: {}, currentRunId: null, talkingTo: null }, send, decisionRun: null };
});

describe("Home is where the member meets the Advisor (F45)", () => {
  it("shows her face and greeting, and typing talks to her on Home", async () => {
    render(<Welcome health={health} />);
    const home = screen.getByTestId("advisor-home");
    expect(within(home).getByRole("button", { name: "Talk to Advisor" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("advisor-line")).toHaveTextContent("Good afternoon, Sreedhar."));
    expect(api.fetchOpening).toHaveBeenCalledWith(expect.any(Number), "home");
    fireEvent.change(screen.getByLabelText("What are you deciding?"), { target: { value: "What's the situation in Dubai?" } });
    fireEvent.click(screen.getByRole("button", { name: /^Ask/ }));
    expect(send).toHaveBeenCalledWith("What's the situation in Dubai?");
    expect(window.location.hash).toBe("#/"); // she answers here; nothing moves to the boardroom yet
  });

  it("shows her last words", () => {
    workspace.state.turns = [{ id: "l1", role: "lane", text: "So the question is whether to open a small office in Dubai.", kind: "narration" }];
    render(<Welcome health={health} />);
    expect(screen.getByTestId("advisor-line")).toHaveTextContent("So the question is whether to open a small office in Dubai.");
  });

  it("the proposed team is agreed on Home, then the boardroom opens", async () => {
    workspace.state.runs = { r1: proposed };
    workspace.state.currentRunId = "r1";
    render(<Welcome health={health} />);
    const panel = screen.getByTestId("team-approval");
    expect(panel).toHaveTextContent("anyone else, or fewer?");
    fireEvent.click(within(panel).getByRole("button", { name: /Take Librarian off the team/ }));
    fireEvent.click(within(panel).getByRole("button", { name: /Approve and run/ }));
    await waitFor(() => expect(api.approveRun).toHaveBeenCalledWith("r1", true, { remove: ["a2"] }));
    await waitFor(() => expect(window.location.hash).toBe("#/boardroom"));
  });

  it("the face of the agent the founder is talking to", () => {
    workspace.state.talkingTo = "devils_advocate";
    render(<Welcome health={health} />);
    expect(within(screen.getByTestId("advisor-home")).getByRole("button", { name: "Talk to Devil's Advocate" })).toBeInTheDocument();
  });
});

describe("the workspace state", () => {
  it("a proposed team to agree, and who the founder is talking to", () => {
    const started = reducer(initialState, { type: "run", runId: "r1", message: "Should we open a Dubai office?" });
    const event = { seq: 1, type: "team.proposed", run_id: "r1", agent_id: null, at: "2026-12-02T16:00:00Z", data: { intent: "decision", team: [], needs_approval: true, agree: true } };
    const next = reducer(started, { type: "event", event: event as never });
    expect(next.runs.r1?.agree).toBe(true);
    expect(next.runs.r1?.awaitingApproval).toBe(true);
    expect(reducer(next, { type: "talking", agent: "financial_analyst" }).talkingTo).toBe("financial_analyst");
  });
});
