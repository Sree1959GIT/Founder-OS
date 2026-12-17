import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Figure } from "@/components/common";
import { BriefAnswer } from "@/components/chat/AnswerCard";
import { briefAnswer, figureSize, isDecisionQuestion, tableTopic, topicOf } from "@/lib/format";

/** M7b founder gate (2026-11-26/27): regression tests for F20–F27. Fakes only. */

describe("F20 a figure is never cut off", () => {
  it("shows the whole figure, with no ellipsis or truncation", () => {
    render(<Figure value="$172,280.45" />);
    const figure = screen.getByTestId("figure");
    expect(figure).toHaveTextContent("$172,280.45");
    expect(figure.className).not.toMatch(/truncate|text-ellipsis|line-clamp/);
    expect(figure.className).toContain("[overflow-wrap:anywhere]");
  });

  it("steps a long figure down a size, then lets it wrap", () => {
    expect(figureSize("$9,500")).toBe("text-[22px]");
    expect(figureSize("$172,280.45")).toBe("text-[19px]");
    expect(figureSize("$12,255,344,000.00")).toBe("text-[16px]");
  });
});

describe("F24 the table shows the current topic", () => {
  it("names the topic of a question in a few words", () => {
    expect(topicOf("Should we open a Dubai office?")).toBe("Dubai office");
    expect(topicOf("What is our runway?")).toBe("Runway"); // the words; F28 decides whether it is used
    expect(topicOf("Should we hire two more engineers?")).toBe("Two more engineers");
    expect(topicOf("Should we open a Dubai office? · changed: only two people")).toBe("Dubai office");
  });

  it("never says 'This decision', and follows each new question", () => {
    const dubai = { message: "Should we open a Dubai office?", subject: "This decision" };
    expect(tableTopic(dubai, { message: dubai.message, isDecision: true })).toBe("Dubai office");
    expect(tableTopic({ ...dubai, subject: "A full Dubai office" }, null)).toBe("Dubai office");
    expect(tableTopic(dubai, { message: "Should we raise our prices by 10%?", isDecision: false })).toBe("Raising prices by 10%");
    // Accept and Ask more are steps of the open decision: the topic stays.
    expect(tableTopic(dubai, { message: 'Go with "Partner or distributor": write the decision memo.', isDecision: false })).toBe("Dubai office");
  });
});

describe("F22 the app always opens on Welcome", () => {
  afterEach(() => {
    window.localStorage.clear();
    window.location.hash = "";
    vi.unstubAllGlobals();
  });

  it("never reopens it, and Home shows no old open-decision banner (B3-fix2 item 7: threads only)", async () => {
    const { reducer, initialState } = await import("@/lib/workspace");
    const { save } = await import("@/lib/persist");
    let s = reducer(initialState, { type: "session", id: "s1" });
    s = reducer(s, { type: "run", runId: "r1", message: "Should we open a Dubai office?" });
    s = reducer(s, { type: "turn", turn: { id: "you-1", role: "you", text: "Should we open a Dubai office?" } });
    s = reducer(s, { type: "turn", turn: { id: "advisor-r1", role: "advisor", runId: "r1" } });
    const r1 = s.runs.r1;
    if (!r1) throw new Error("no run");
    s = { ...s, runs: { ...s.runs, r1: { ...r1, decisionType: "new_office", status: "done" } } };
    save(s);
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    vi.stubGlobal("EventSource", undefined);
    const { default: App } = await import("@/App");
    render(<App />);
    expect(await screen.findByTestId("welcome")).toBeInTheDocument();
    expect(screen.queryByTestId("boardroom")).not.toBeInTheDocument();
    // B3-fix2 item 7 (15 Dec evening): the old banner ("You have an open decision: Dubai office. Continue") said
    // "open" while the thread was Decided; Home shows the threads only ("Continue a discussion")
    expect(screen.queryByTestId("open-decision")).not.toBeInTheDocument();
    expect(screen.queryByText(/You have an open decision/)).not.toBeInTheDocument();
    window.location.hash = "#/boardroom";
    expect(await screen.findByTestId("boardroom")).toBeInTheDocument();
    // What was said before stays folded: the Advisor does not recite it.
    const earlier = screen.getAllByTestId("earlier-turns")[0];
    expect(earlier).toHaveTextContent("Earlier in this conversation (2)");
    expect(earlier).not.toHaveAttribute("open");
  });
});

describe("F23 the Advisor answers in 3 sentences or fewer", () => {
  const wall = [
    "Open through a partner first. It keeps the runway above 14 months. A full office costs $1.5M more a year.",
    "The Verifier checked every figure.",
    "",
    "**Kill criteria**",
    "- Revenue under $40k by June",
    "- Partner churn over 10 %",
    "",
    "**Predictions**",
    "1. Two clients sign by Q2.",
  ].join("\n");

  it("keeps three sentences, and a decimal figure is not a sentence end", () => {
    const { brief, more } = briefAnswer(wall);
    expect(brief).toBe("Open through a partner first. It keeps the runway above 14 months. A full office costs $1.5M more a year.");
    expect(more).toBe(true);
    expect(briefAnswer("Runway is 14.2 months.").more).toBe(false);
    // a short answer followed by lists: the lists never reach the brief
    const short = briefAnswer("Go partner-first.\n\n**Kill criteria**\n- Revenue under $40k\n- Churn over 10 %");
    expect(short).toEqual({ brief: "Go partner-first.", more: true });
  });

  it("folds the rest under Full answer", () => {
    render(<BriefAnswer text={wall} streaming={false} />);
    expect(screen.getByTestId("answer-brief").querySelector("p")).not.toHaveTextContent("Kill criteria");
    expect(screen.getByTestId("answer-full")).not.toHaveAttribute("open");
  });
});

describe("F28 chit-chat never becomes a topic or an open decision", () => {
  const dubai = { message: "Should we open a Dubai office?", subject: "A full Dubai office" };

  it("knows a decision question from small talk, meta-questions and requests", () => {
    for (const q of [
      "Should we open a Dubai office?",
      "Can we afford two more engineers this year?",
      "Open a Dubai office",
      "Should we hire a sales agent in Dubai?",
      "Should we hire a financial advisor?",
    ]) {
      expect(isDecisionQuestion(q), q).toBe(true);
    }
    for (const q of [
      "I want to know like why the analyst said that",
      "But right now I want him to explain",
      "why are you speaking for the Financial Analyst?",
      "introduce the team",
      "What is our runway?",
      "hello",
    ]) {
      expect(isDecisionQuestion(q), q).toBe(false);
    }
  });

  it("keeps the topic as it was", () => {
    expect(tableTopic(dubai, { message: "I want to know like why…", isDecision: false })).toBe("Dubai office");
    expect(tableTopic(dubai, { message: "why are you speaking for the Financial Analyst?", isDecision: false })).toBe("Dubai office");
    expect(tableTopic(null, { message: "introduce the team", isDecision: false })).toBe("Your next decision");
  });

  it("never offers small talk as the open decision on Welcome", async () => {
    const { reducer, initialState } = await import("@/lib/workspace");
    const { save } = await import("@/lib/persist");
    let s = reducer(initialState, { type: "session", id: "s1" });
    s = reducer(s, { type: "run", runId: "chat", message: "But right now I want him to explain" });
    const chat = s.runs.chat;
    if (!chat) throw new Error("no run");
    s = { ...s, runs: { chat: { ...chat, decisionType: "general", status: "done" } } };
    save(s);
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    vi.stubGlobal("EventSource", undefined);
    const { default: App } = await import("@/App");
    render(<App />);
    expect(await screen.findByTestId("welcome")).toBeInTheDocument();
    expect(screen.queryByTestId("open-decision")).not.toBeInTheDocument();
    window.localStorage.clear();
    vi.unstubAllGlobals();
  });
});

describe("F30 one theme for the whole app, light and dark", () => {
  afterEach(() => {
    window.localStorage.clear();
    vi.unstubAllGlobals();
  });

  it("a first visit follows the system; the choice is kept per viewer", async () => {
    const { initialTheme, applyTheme, THEME_KEY } = await import("@/lib/theme");
    vi.stubGlobal("matchMedia", (q: string) => ({ matches: q.includes("light") }) as MediaQueryList);
    expect(initialTheme()).toBe("light");
    window.localStorage.setItem(THEME_KEY, "dark");
    expect(initialTheme()).toBe("dark");
    applyTheme("light");
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("F29 F31: the toggle sets the theme on <html>, Home and the logo go to Welcome, and navigating never changes it", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    vi.stubGlobal("EventSource", undefined);
    const { applyTheme, THEME_KEY } = await import("@/lib/theme");
    applyTheme("dark");
    const { default: App } = await import("@/App");
    render(<App />);
    fireEvent.click(await screen.findByTestId("theme-toggle"));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(window.localStorage.getItem(THEME_KEY)).toBe("light");
    expect(screen.getByRole("link", { name: "Home" })).toHaveAttribute("href", "#/");
    expect(screen.getByTestId("logo-home")).toHaveAttribute("href", "#/");
    expect(screen.getByRole("link", { name: "Workspace" })).toHaveAttribute("href", "#/boardroom");
    // No page carries its own theme: the same colours on every page.
    expect(document.querySelector(".theme-cream")).toBeNull();
    for (const hash of ["#/activity", "#/memo", "#/boardroom", "#/settings", "#/"]) {
      window.location.hash = hash;
      window.dispatchEvent(new HashChangeEvent("hashchange"));
      await new Promise((r) => setTimeout(r, 0));
      expect(document.documentElement.dataset.theme, hash).toBe("light");
      expect(document.querySelector(".theme-cream"), hash).toBeNull();
    }
  });
});

describe("F33 nothing floats over content", () => {
  it("no component draws a fixed pill at the bottom of the page (the phone's own Accept bar aside)", async () => {
    const { readFileSync, readdirSync } = await import("node:fs");
    const { join } = await import("node:path");
    const walk = (dir: string): string[] =>
      readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? walk(join(dir, e.name)) : e.name.endsWith(".tsx") && !e.name.includes("test") ? [join(dir, e.name)] : []));
    // A full-width bar the page leaves room for (the phone's Accept bar, inset-x-0) is docked, not floating.
    const floating = walk("src").filter((f) =>
      // every quoted or template string (className="…", cn("…"), `…`) that makes something fixed at the bottom
      (readFileSync(f, "utf-8").match(/["`][^"`]*\bfixed\b[^"`]*["`]/g) ?? []).some((c) => /bottom-\d/.test(c) && !c.includes("inset-x-0")),
    );
    expect(floating).toEqual([]);
  });
});

describe("F34 never 'six advisors'", () => {
  it("the headline and How it works say a team of advisors", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    const { Welcome } = await import("@/components/welcome/Welcome");
    const { WorkspaceProvider } = await import("@/lib/workspace");
    const { VoiceProvider } = await import("@/lib/voiceContext");
    render(
      <WorkspaceProvider>
        <VoiceProvider>
          <Welcome health={{ kind: "loading" }} />
        </VoiceProvider>
      </WorkspaceProvider>,
    );
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Ask a hard question. A team of AI advisors argues it out. You decide.");
    expect(screen.getByTestId("welcome")).not.toHaveTextContent(/six/i);
    vi.unstubAllGlobals();
  });
});

describe("F32 the Prioritisation Matrix explains itself", () => {
  it("every quadrant has plain words; a move says what changed", async () => {
    const { QUADRANTS, movedLine } = await import("@/lib/priorities");
    expect(QUADRANTS.find((q) => q.name === "Plan carefully")?.help).toBe("Plan carefully: high value but hard to do. Break it into steps first.");
    expect(QUADRANTS.map((q) => q.name).sort()).toEqual(["Do now", "Drop", "Plan carefully", "Quick wins"]);
    const score = (quadrant: string, rank: number) => ({ name: "Dubai", quadrant, rank, total: 3, value: 0.8, feasibility: 0.6, cost: null }) as never;
    expect(movedLine("Dubai", score("Plan carefully", 2), score("Do now", 1))).toBe("Dubai: Moved from Plan carefully to Do now; rank 2 → 1.");
    expect(movedLine("Dubai", score("Do now", 1), score("Do now", 1))).toBe("Dubai: Still in Do now; rank stays 1.");
  });

  it("hovering or focusing a quadrant shows its help, and a bubble shows its title and scores", async () => {
    const { PriorityMatrix } = await import("@/components/memo/PriorityMatrix");
    const view = {
      criteria: [
        { name: "Revenue", axis: "value", direction: "benefit", weight: 0.5 },
        { name: "Effort", axis: "feasibility", direction: "cost", weight: 0.5 },
      ],
      options: [{ name: "Dubai office", cost: 50000, scores: { Revenue: 4, Effort: 2 } }],
      scoring: { options: [{ name: "Dubai office", quadrant: "Plan carefully", rank: 1, total: 3.2, value: 0.75, feasibility: 0.25, cost: 50000 }], weights: { Revenue: 0.5, Effort: 0.5 } },
    };
    vi.stubGlobal("fetch", vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify(view), { status: 200 }))));
    render(<PriorityMatrix />);
    const bubble = await screen.findByRole("button", { name: /Dubai office: Plan carefully, rank 1/ });
    fireEvent.focus(screen.getAllByTestId("matrix-quadrant")[0] as HTMLElement);
    expect(screen.getByTestId("matrix-hint")).toHaveTextContent("Plan carefully: high value but hard to do. Break it into steps first.");
    fireEvent.focus(bubble);
    expect(screen.getByTestId("matrix-hint")).toHaveTextContent("Dubai office · value 4.0/5 · feasibility 2.0/5 · score 3.20 · rank 1");
    vi.unstubAllGlobals();
  });
});

describe("F28 a re-run or memo of the decision stays the open decision", () => {
  it("keeps runs with the same decision's frame, never small talk", async () => {
    const { openDecision, decisionQuestion } = await import("@/lib/workspace");
    const frame = { type: "new_office", subject: "A full Dubai office", options: [] } as never;
    const run = (id: string, message: string, startedAt: string, withFrame = true) =>
      ({ id, message, startedAt, frame: withFrame ? frame : null, decisionType: withFrame ? "new_office" : null }) as never;
    const asked = run("a", "Should we open a Dubai office?", "2026-11-28T10:00:00Z");
    const rerun = run("b", "Re-run the Financial Analyst assuming two hires", "2026-11-28T10:05:00Z");
    const chat = { ...(run("c", "But right now I want him to explain", "2026-11-28T10:06:00Z") as object), frame: { type: "general", subject: "This decision" } } as never;
    expect((openDecision([asked, rerun, chat]) as { id: string } | null)?.id).toBe("b");
    expect(decisionQuestion([asked, rerun, chat])).toBe("Should we open a Dubai office?");
    expect(openDecision([chat])).toBeNull();
  });
});
