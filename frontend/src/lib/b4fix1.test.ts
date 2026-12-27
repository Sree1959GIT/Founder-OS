import { describe, expect, it } from "vitest";

import { initialState, reducer, type Turn, type WorkspaceState } from "@/lib/workspace";
import type { AgentEvent } from "@/lib/api";

/** B4-fix1 (the founder's Windows findings, 25-27 Dec). Fakes only. */

const you = (text: string): Turn => ({ id: `you-${text}`, role: "you", text });
const reply = (text: string): Turn => ({ id: `reply-${text}`, role: "lane", text, kind: "reply" });
const narration = (text: string, seq = 1) =>
  ({ type: "narration", run_id: "r1", seq, data: { session_id: "s1", text, kind: "deeper" } }) as unknown as AgentEvent;
const lines = (state: WorkspaceState) => state.turns.flatMap((t) => (t.role === "lane" ? [t.text] : []));
const start = reducer(reducer(initialState, { type: "session", id: "s1" }), { type: "turn", turn: you("Hello") });

describe("F12: each line once in the transcript", () => {
  it("the words said take the place of the line the app had written", () => {
    let state = reducer(start, { type: "event", event: narration("Want a deeper look?") });
    state = reducer(state, { type: "said", text: "Shall we dig into it?", shown: "Want a deeper look?" });
    expect(lines(state)).toEqual(["Shall we dig into it?"]);
  });

  it("whichever comes first, the voice or the event", () => {
    let state = reducer(start, { type: "said", text: "Shall we dig into it?", shown: "Want a deeper look?" });
    state = reducer(state, { type: "event", event: narration("Want a deeper look?") });
    state = reducer(state, { type: "said", text: "Go ahead, I'm listening.", shown: "Of course. Go ahead, I'm listening." });
    state = reducer(state, { type: "turn", turn: reply("Of course. Go ahead, I'm listening.") });
    expect(lines(state)).toEqual(["Shall we dig into it?", "Go ahead, I'm listening."]);
  });

  it("a line written before the owner's turn and said after it moves down", () => {
    let state = reducer(start, { type: "event", event: narration("Want a deeper look?") });
    state = reducer(state, { type: "turn", turn: you("Hold on") });
    state = reducer(state, { type: "said", text: "Shall we dig into it?", shown: "Want a deeper look?" });
    expect(state.turns.map((t) => ("text" in t ? t.text : ""))).toEqual(["Hello", "Hold on", "Shall we dig into it?"]);
  });
});
