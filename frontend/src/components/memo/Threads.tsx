import { ArrowRight, Loader2, MessagesSquare, Plus } from "lucide-react";
import { useEffect, useState } from "react";

import { Pill } from "@/components/common";
import type { ThreadView } from "@/lib/api";
import { cn } from "@/lib/utils";

const STATUS: Record<ThreadView["status"], { label: string; tone: "amber" | "ok" | "info" | "neutral" }> = {
  open: { label: "Open", tone: "info" },
  kept: { label: "Kept open", tone: "amber" },
  proposed: { label: "Proposed", tone: "amber" },
  decided: { label: "Decided", tone: "ok" },
  dropped: { label: "Dropped", tone: "neutral" },
};

/** How many Home shows before "Show all". */
const SHOWN = 3;

/**
 * B3 A2 (MEETING_SPEC §11.47): Home offers "Continue a discussion" (the open and kept threads, newest first, each with
 * its one-line status) or "Start something new". The buttons say what the owner would say.
 * B4-fix1 F11: three new threads pushed both Dubai threads out of sight; "Show all (5)" lists every waiting one.
 */
export function ContinueDiscussion({
  threads,
  onContinue,
  onNew,
}: {
  threads: ThreadView[];
  onContinue: (thread: ThreadView) => void;
  onNew: () => void;
}) {
  // B3-fix4 B1 (17 Dec: no sign of anything after a click, and a second click started a second opening): one click
  // opens it, the button says "Opening…" and further clicks are ignored until the page moves (or 20 s pass)
  const [opening, setOpening] = useState<string | null>(null);
  useEffect(() => {
    if (!opening) return;
    const timer = window.setTimeout(() => setOpening(null), 20_000);
    return () => window.clearTimeout(timer);
  }, [opening]);
  const [all, setAll] = useState(false);
  const waiting = threads.filter((t) => t.status === "open" || t.status === "kept" || t.status === "proposed");
  if (!waiting.length) return null;
  const shown = all ? waiting : waiting.slice(0, SHOWN);
  return (
    <section
      aria-labelledby="continue-title"
      className="flex flex-col gap-2 rounded-2xl border border-border bg-card p-4"
      data-testid="continue-discussion"
    >
      <h2 id="continue-title" className="flex items-center gap-2 text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
        <MessagesSquare aria-hidden="true" className="h-4 w-4" />
        Continue a discussion
      </h2>
      <ul id="continue-list" className="flex flex-col gap-1">
        {shown.map((t) => (
          <li key={t.id}>
            <button
              type="button"
              onClick={() => {
                if (opening) return; // one opening at a time
                setOpening(t.id);
                onContinue(t);
              }}
              aria-busy={opening === t.id}
              aria-disabled={opening !== null}
              className={cn(
                "flex min-h-[44px] w-full items-center gap-3 rounded-lg px-2 text-left hover:bg-accent",
                opening !== null && opening !== t.id && "opacity-60",
              )}
              data-testid="thread-continue"
            >
              <span className="min-w-0 flex-1">
                <span className="block font-semibold">{t.title}</span>
                <span className="block text-[13px] text-muted-foreground">{opening === t.id ? "Opening…" : t.line}</span>
              </span>
              {opening === t.id ? (
                <Loader2 aria-hidden="true" className="h-4 w-4 shrink-0 animate-spin" data-testid="thread-opening" />
              ) : (
                <ArrowRight aria-hidden="true" className="h-4 w-4 shrink-0" />
              )}
            </button>
          </li>
        ))}
      </ul>
      {waiting.length > SHOWN ? (
        <button
          type="button"
          onClick={() => setAll(!all)}
          aria-expanded={all}
          aria-controls="continue-list"
          className="inline-flex min-h-[44px] items-center self-start rounded-lg px-2 text-[13px] font-semibold underline underline-offset-4 hover:bg-accent"
          data-testid="thread-show-all"
        >
          {all ? "Show fewer" : `Show all (${waiting.length})`}
        </button>
      ) : null}
      <button
        type="button"
        onClick={onNew}
        className="inline-flex min-h-[44px] items-center gap-1.5 self-start rounded-full border border-border-strong px-4 text-[13px] font-semibold"
        data-testid="thread-new"
      >
        <Plus aria-hidden="true" className="h-3.5 w-3.5" />
        Start something new
      </button>
    </section>
  );
}

/** B3 A4: the Decisions page lists every thread with its status; a decided (or B3-fix2: proposed) thread links its
 * memo. */
export function ThreadList({ threads, onMemo }: { threads: ThreadView[]; onMemo: (path: string) => void }) {
  if (!threads.length) return null;
  return (
    <section aria-labelledby="threads-title" className="flex flex-col gap-2 rounded-2xl border border-border bg-card p-4" data-testid="thread-list">
      <h2 id="threads-title" className="text-[13px] font-semibold uppercase tracking-[0.06em] text-muted-foreground">
        Discussions
      </h2>
      <ul className="flex flex-col divide-y divide-border">
        {threads.map((t) => {
          const memo = t.memos[t.memos.length - 1];
          return (
            <li key={t.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2" data-testid="thread-row">
              <span className="min-w-0 flex-1">
                <span className="block font-semibold">{t.title}</span>
                <span className="block text-[13px] text-muted-foreground">{t.line}</span>
                {t.context?.length ? (
                  <span className="block text-[13px] text-muted-foreground" data-testid="thread-context">
                    In your words: “{t.context[t.context.length - 1]}”
                  </span>
                ) : null}
              </span>
              <Pill tone={STATUS[t.status].tone}>{STATUS[t.status].label}</Pill>
              {(t.status === "decided" || t.status === "proposed") && memo ? (
                <button
                  type="button"
                  onClick={() => onMemo(memo)}
                  className={cn("inline-flex min-h-[44px] items-center rounded-full border border-border-strong px-3 text-[13px] font-semibold")}
                  data-testid="thread-memo"
                >
                  Open the memo
                </button>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
