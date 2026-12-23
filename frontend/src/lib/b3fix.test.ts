import { describe, expect, it } from "vitest";

import { MIC_AUDIO } from "@/lib/voice";
import { initialState, reducer, type Turn } from "@/lib/workspace";

/** B3-fix (founder's Windows test, 15 Dec). Fakes only. */

const you = (text: string): Turn => ({ id: `you-${text}`, role: "you", text });
const reply = (text: string): Turn => ({ id: `reply-${text}`, role: "lane", text, kind: "reply" });

describe("item 1: the browser takes its own speech out of the mic", () => {
  it("asks for echo cancellation and noise suppression", () => {
    expect(MIC_AUDIO).toMatchObject({ echoCancellation: true, noiseSuppression: true });
  });
});

describe("item 2: every line said aloud is in the transcript", () => {
  it("adds each agent's spoken answer with its name, between the founder's turns", () => {
    let state = reducer(initialState, { type: "turn", turn: you("Priya, what's your take on what Victor mentioned?") });
    state = reducer(state, { type: "said", text: "We would need one local hire to start.", who: "Priya" });
    state = reducer(state, { type: "turn", turn: you("Victor, what do you advise?") });
    state = reducer(state, { type: "said", text: "Test demand with a pilot first.", who: "Victor" });
    const rows = state.turns.map((t) => (t.role === "you" ? `you: ${t.text}` : t.role === "lane" ? `${t.who ?? "Meera"}: ${t.text}` : ""));
    expect(rows).toEqual([
      "you: Priya, what's your take on what Victor mentioned?",
      "Priya: We would need one local hire to start.",
      "you: Victor, what do you advise?",
      "Victor: Test demand with a pilot first.",
    ]);
  });

  it("never shows a reply twice: the outcome's reply and the same line heard", () => {
    let state = reducer(initialState, { type: "turn", turn: you("Nobody is speaking.") });
    state = reducer(state, { type: "turn", turn: reply("Leo is still working on your question.") });
    state = reducer(state, { type: "said", text: "Leo is still working on your question." });
    state = reducer(state, { type: "said", text: "Here is the market view.", who: "Leo" });
    state = reducer(state, { type: "turn", turn: reply("Here is the market view.") });
    expect(state.turns.filter((t) => t.role === "lane")).toHaveLength(2);
  });

  it("keeps the same words said again after a new founder turn", () => {
    let state = reducer(initialState, { type: "said", text: "Let's carry on." });
    state = reducer(state, { type: "turn", turn: you("Okay.") });
    state = reducer(state, { type: "said", text: "Let's carry on." });
    expect(state.turns.filter((t) => t.role === "lane")).toHaveLength(2);
  });
});
