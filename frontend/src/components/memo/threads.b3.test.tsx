import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ContinueDiscussion, ThreadList } from "@/components/memo/Threads";
import type { ThreadView } from "@/lib/api";

/** B3 A2, A4: "Continue a discussion" on Home and the threads on the Decisions page. Fakes only. */
const thread = (over: Partial<ThreadView>): ThreadView => ({
  id: "thr_0000000001",
  title: "Dubai office",
  question: "Should we open an office in Dubai?",
  status: "kept",
  line: "Kept open on 14 Dec: the team leaned towards Travel-led pilot.",
  decision: "",
  memos: [],
  team: ["financial_analyst"],
  open_items: [],
  updated: "2026-12-14T16:00:00+00:00",
  meetings: 1,
  ...over,
});

describe("B3 A2: Home offers Continue a discussion or Start something new", () => {
  it("lists the open and kept threads, newest first, with their one-line status", () => {
    const onContinue = vi.fn();
    const onNew = vi.fn();
    render(
      <ContinueDiscussion
        threads={[thread({}), thread({ id: "thr_2", title: "CFO hire", status: "decided" })]}
        onContinue={onContinue}
        onNew={onNew}
      />,
    );
    const rows = screen.getAllByTestId("thread-continue");
    expect(rows).toHaveLength(1); // a decided thread is not offered
    const [row] = rows;
    if (!row) throw new Error("no thread offered");
    expect(row).toHaveTextContent("Dubai office");
    expect(row).toHaveTextContent("Kept open on 14 Dec");
    fireEvent.click(row);
    expect(onContinue).toHaveBeenCalledWith(expect.objectContaining({ title: "Dubai office" }));
    fireEvent.click(screen.getByTestId("thread-new"));
    expect(onNew).toHaveBeenCalled();
  });

  it("shows nothing when no thread waits", () => {
    const { container } = render(<ContinueDiscussion threads={[]} onContinue={vi.fn()} onNew={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("B3 A4: Decisions lists the threads with status; a decided one links its memo", () => {
  it("shows each status in words and opens the memo of a decided thread", () => {
    const onMemo = vi.fn();
    render(
      <ThreadList
        threads={[
          thread({ context: ["Local customers are asking for a place to visit"] }),
          thread({ id: "thr_2", title: "CFO hire", status: "decided", memos: ["decisions/2026-12-14-cfo.md"] }),
        ]}
        onMemo={onMemo}
      />,
    );
    const rows = screen.getAllByTestId("thread-row");
    expect(rows[0]).toHaveTextContent("Kept open");
    expect(rows[1]).toHaveTextContent("Decided");
    // B4b (6.4): his own words, marked as his, beside the title and never in it
    expect(screen.getAllByTestId("thread-context")).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("In your words: “Local customers are asking for a place to visit”");
    expect(screen.getAllByTestId("thread-memo")).toHaveLength(1);
    fireEvent.click(screen.getByTestId("thread-memo"));
    expect(onMemo).toHaveBeenCalledWith("decisions/2026-12-14-cfo.md");
  });
});
