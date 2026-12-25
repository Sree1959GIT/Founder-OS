import { ArrowRight, Check, Lock } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { Proposal } from "@/components/activity/AgentActivity";
import {
  Face,
  memberOf,
  TEAM,
  WELCOME_TEAM,
} from "@/components/boardroom/faces";
import { KpiRow } from "@/components/canvas/Canvas";
import { MicButton } from "@/components/chat/VoiceControls";
import { ContinueDiscussion } from "@/components/memo/Threads";
import { onHomeNow } from "@/hooks/useRoute";
import { useThreads } from "@/hooks/useThreads";
import { Button } from "@/components/ui/button";
import { useCatalog } from "@/hooks/useCatalog";
import type { HealthState } from "@/hooks/useHealth";
import { fetchOpening } from "@/lib/api";
import { unlockAudio } from "@/lib/audioUnlock";
import { useVoice } from "@/lib/voiceContext";
import { useWorkspace } from "@/lib/workspace";
import { cn } from "@/lib/utils";

const EXAMPLES = [
  "Should we open a Dubai office?",
  "Can we afford two more engineers this year?",
  "Should we raise our prices by 10%?",
];

const STEPS = [
  {
    n: "1",
    title: "You ask",
    text: "Type or say the decision on your mind, in your own words.",
  },
  {
    n: "2",
    title: "Your team debates",
    text: "A team of 2 to 8 advisors, picked for your question, reads your numbers and notes, argues it out and checks each other.",
  },
  {
    n: "3",
    title: "You get a clear choice",
    text: "Options with costs and risks, one proposal, and a memo you can keep.",
  },
];

/** The small chip that says which AI the team uses (founder F6): a verified key, or Qwen on our server. */
export function KeyChip({ health }: { health: HealthState }) {
  const cloud =
    health.kind === "ready"
      ? health.data.dependencies.find((d) => d.name === "cloud")
      : undefined;
  const model = cloud?.info["ai_model"] as
    | { text?: string; verified?: boolean; cooling?: boolean }
    | null
    | undefined;
  const local = health.kind === "ready" ? health.data.local_model : null;
  const on =
    cloud?.info["cloud_allowed"] === true &&
    cloud?.info["cloud_usable"] !== false &&
    Boolean(model?.text);
  return (
    <a
      href="#/settings"
      className="inline-flex min-h-[36px] items-center gap-1.5 rounded-full border border-border-strong bg-card px-3 text-xs font-medium text-foreground hover:no-underline"
      data-testid="key-chip"
    >
      {on ? (
        <Check aria-hidden="true" className="h-3.5 w-3.5 text-ok" />
      ) : (
        <Lock aria-hidden="true" className="h-3.5 w-3.5 text-ok" />
      )}
      {on
        ? model?.cooling
          ? model.text
          : `Key verified · ${model?.text}`
        : local
          ? `Private · ${local.text}`
          : "Private · Qwen on our server"}
    </a>
  );
}

/** The first sentences of an answer: Home shows her short answer; the full one is in the boardroom. */
const short = (text: string, sentences = 3) =>
  (text.match(/[^.!?]+[.!?]+(\s|$)/g) ?? [text])
    .slice(0, sentences)
    .join("")
    .trim();

/** M7g-2a (brief item 1, F45): Home is where the member meets the Advisor. Her face, her last words, and Talk. */
function AdvisorOnHome() {
  const { state } = useWorkspace();
  const voice = useVoice();
  const catalog = useCatalog();
  const [opening, setOpening] = useState("");
  const run = state.currentRunId ? state.runs[state.currentRunId] : undefined;
  const who = state.talkingTo ?? "advisor";
  // B3-fix4 B6: hands-free listening to this face (the Advisor's: hands-free with no other agent chosen)
  const handsFree = voice.on && voice.mode === "duplex" && (voice.talkingTo?.id ?? "advisor") === who;
  useEffect(() => {
    let live = true;
    fetchOpening(new Date().getHours(), "home")
      .then(
        (o) =>
          live &&
          setOpening(
            o.ask_name
              ? `${o.text} Tap Talk to tell me, or add your name in Settings → You.`
              : o.text,
          ),
      )
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  const { on: voiceOn, greet } = voice;
  useEffect(() => {
    if (voiceOn && onHomeNow()) greet("home"); // B3-fix4 B5: never from a render during a move off Home
  }, [voiceOn, greet]);
  const lane = [...state.turns].reverse().find((t) => t.role === "lane");
  const answer =
    run && run.status === "done" && !run.agree && run.intent !== "decision"
      ? short(run.answer)
      : "";
  const line =
    voice.saying ||
    answer ||
    (lane && lane.role === "lane" ? lane.text : "") ||
    opening;
  const waiting = run?.awaitingApproval && run.agree;
  return (
    <section
      className="flex flex-col gap-4"
      aria-label="Your Advisor"
      data-testid="advisor-home"
    >
      <div className="flex items-start gap-4 rounded-[22px] border border-border bg-card p-4 sm:p-5">
        <div className="flex shrink-0 flex-col items-center gap-1">
          <button
            type="button"
            onClick={() => void voice.talkTo(who, memberOf(who).name)}
            className={cn("rounded-full bg-ink p-2 transition-shadow", handsFree && "shadow-[0_0_0_3px_var(--signal,#e5533d)]")}
            aria-label={handsFree ? `Stop listening hands-free to ${memberOf(who).name}` : `Talk to ${memberOf(who).name}`}
            aria-pressed={handsFree}
            data-testid="advisor-face"
          >
            <Face type={who} size={64} />
          </button>
          {voice.on ? (
            // B3-fix4 B6: what tapping her face did, in words ("Listening" hands-free; "Hold to talk" otherwise)
            <span className="text-[12px] font-semibold text-muted-foreground" data-testid="voice-mode" aria-live="polite">
              {handsFree ? "Listening" : "Hold to talk"}
            </span>
          ) : null}
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold">{memberOf(who).name}</p>
          <p
            className="mt-1 text-[16px] leading-relaxed"
            aria-live="polite"
            data-testid="advisor-line"
          >
            {line || "Hello. What would you like to look at?"}
          </p>
        </div>
      </div>
      {waiting && run ? (
        <Proposal key={run.id} run={run} catalog={catalog} />
      ) : null}
    </section>
  );
}

/** §11.28 (F101): what the microphone heard, live while the owner speaks, then the last turn with "Correct it":
 * a misheard turn is typed right and sent again (the newest request wins). */
export function HeardLine({
  onCorrect,
}: {
  onCorrect: (said: string) => void;
}) {
  const voice = useVoice();
  if (!voice.on) return null;
  const live = voice.heard.trim();
  const last = voice.lastHeard.trim();
  if (!live && !last) return null;
  return (
    <p
      className="flex flex-wrap items-center gap-2 px-2 text-sm text-muted-foreground"
      data-testid="heard-line"
      aria-live="polite"
    >
      <span>
        {live ? "Hearing" : "Heard"}:{" "}
        <span className="text-foreground">“{live || last}”</span>
      </span>
      {!live ? (
        <button
          type="button"
          onClick={() => {
            onCorrect(last);
            document.getElementById("welcome-ask")?.focus();
          }}
          className="min-h-[32px] rounded-full border border-border-strong px-3 text-xs text-foreground hover:bg-accent"
        >
          Correct it
        </button>
      ) : null}
    </p>
  );
}

export function Welcome({ health }: { health: HealthState }) {
  const { send, state, openThread } = useWorkspace();
  const voice = useVoice();
  const [text, setText] = useState("");
  const threads = useThreads(voice.kept); // B3 A2: the discussions waiting (refetched when a meeting is kept)
  const say = (words: string) => {
    unlockAudio();
    // B3 A2: the buttons say what the owner would say (aloud with voice on, typed otherwise)
    if (!voice.sendText(words)) void send(words);
  };
  const { depth, setDepth } = voice; // MEETING_SPEC §2: the time box of the next meeting

  const call = (question: string) => {
    const q = question.trim();
    if (!q) return;
    unlockAudio(); // iPhone Safari: the first tap unlocks sound for the Advisor's voice
    setText("");
    // M7g-2a (brief item 1): typing talks to the Advisor here, on Home. An agreed discussion moves to the boardroom.
    void send(q);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    call(text);
  };

  return (
    <main
      className="flex min-h-[calc(100vh-61px)] w-full flex-col bg-background text-foreground"
      data-testid="welcome"
    >
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-14 px-4 pb-20 pt-8 sm:px-8 md:pt-14">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* B3-fix2 item 7: no old banner ("You have an open decision", "You kept a meeting open"): Home shows
              the threads only, below ("Continue a discussion") */}
          <span />
          <KeyChip health={health} />
        </div>
        <ContinueDiscussion
          threads={threads}
          onContinue={(thread) => {
            // B3-fix5 C2: opened by its id (spoken with voice on), never its title as words through intent routing
            unlockAudio();
            if (!voice.openThread(thread.id)) void openThread(thread.id, thread.title);
          }}
          onNew={() => {
            say("Start something new");
            document.getElementById("welcome-ask")?.focus();
          }}
        />

        <section
          className="rise flex flex-col gap-6"
          aria-labelledby="welcome-title"
        >
          <h1
            id="welcome-title"
            className="display max-w-5xl text-[44px] leading-[1.02] sm:text-[64px] lg:text-[84px]"
          >
            Ask a hard question. A team of AI advisors argues it out.{" "}
            <em className="not-italic text-signal-soft">You decide.</em>
          </h1>
          <p className="max-w-2xl text-[17px] leading-relaxed text-muted-foreground sm:text-[19px]">
            They read your own numbers, check each other's work, and give you
            clear options with costs and risks. In about four minutes.
          </p>

          <form
            onSubmit={submit}
            className="flex flex-col gap-3 rounded-[22px] border border-border bg-card p-3 shadow-[0_18px_40px_-24px_rgba(20,20,20,0.35)] sm:flex-row sm:items-center"
          >
            <label htmlFor="welcome-ask" className="sr-only">
              What are you deciding?
            </label>
            <input
              id="welcome-ask"
              type="text"
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="What are you deciding?"
              autoComplete="off"
              className="h-14 min-w-0 flex-1 rounded-xl bg-transparent px-4 text-[18px] text-foreground placeholder:text-muted-foreground focus-visible:ring-offset-card"
            />
            <div className="flex items-center gap-2">
              <MicButton big label={voice.on ? undefined : "Talk"} />
              <Button
                type="submit"
                disabled={!text.trim() || state.sending}
                className="h-14 flex-1 gap-2 rounded-full px-6 text-base font-semibold sm:flex-none"
              >
                Ask
                <ArrowRight aria-hidden="true" className="h-4 w-4" />
              </Button>
            </div>
          </form>
          <HeardLine onCorrect={(said) => setText(said)} />
          <AdvisorOnHome />
          {voice.error ? (
            <p role="alert" className="text-sm text-danger">
              {voice.error}
            </p>
          ) : null}

          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <ul className="flex flex-wrap gap-2" aria-label="Example questions">
              {EXAMPLES.map((q) => (
                <li key={q}>
                  <button
                    type="button"
                    onClick={() => call(q)}
                    className="min-h-[44px] rounded-full border border-border-strong bg-card px-4 text-sm text-foreground hover:bg-accent"
                  >
                    {q}
                  </button>
                </li>
              ))}
            </ul>
            <div className="flex flex-col items-start gap-1 sm:items-end">
              <div
                role="group"
                aria-label="How deep"
                className="inline-flex rounded-full border border-border-strong bg-card p-1"
              >
                {(["quick", "thorough"] as const).map((d) => (
                  <button
                    key={d}
                    type="button"
                    aria-pressed={depth === d}
                    onClick={() => setDepth(d)}
                    className={cn(
                      "min-h-[40px] whitespace-nowrap rounded-full px-4 text-sm",
                      depth === d
                        ? "bg-foreground font-semibold text-background"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {d === "quick" ? "Quick · ~5 min" : "Thorough · ~15 min"}
                  </button>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                {depth === "quick"
                  ? "About 5 minutes of talk: a guide, never a limit."
                  : "About 15 minutes of talk, with a pre-mortem."}
              </p>
            </div>
          </div>
        </section>

        <section aria-labelledby="how-title" className="flex flex-col gap-5">
          <h2
            id="how-title"
            className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground"
          >
            How it works
          </h2>
          <ol className="grid grid-cols-1 gap-4 md:grid-cols-3">
            {STEPS.map((step) => (
              <li
                key={step.n}
                className="flex flex-col gap-2 rounded-2xl border border-border bg-card p-5"
              >
                <span className="display text-[40px] leading-none text-signal-soft">
                  {step.n}
                </span>
                <span className="text-[17px] font-semibold">{step.title}</span>
                <span className="text-sm leading-relaxed text-muted-foreground">
                  {step.text}
                </span>
              </li>
            ))}
          </ol>
        </section>

        <section aria-labelledby="team-title" className="flex flex-col gap-5">
          <h2
            id="team-title"
            className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground"
          >
            Meet your team
          </h2>
          <ul
            className="flex snap-x gap-3 overflow-x-auto pb-2 md:grid md:grid-cols-7 md:overflow-visible"
            data-testid="meet-team"
          >
            {["advisor", ...WELCOME_TEAM].map((type) => (
              <li
                key={type}
                className="flex w-[150px] shrink-0 snap-start flex-col items-center gap-2 rounded-2xl border border-border bg-card p-4 text-center md:w-auto"
              >
                <span className="rounded-full bg-ink p-2">
                  <Face type={type} size={52} />
                </span>
                <span className="text-sm font-semibold">
                  {memberOf(type).name}
                </span>
                <span className="text-xs leading-snug text-muted-foreground">
                  {TEAM[type]?.role}
                </span>
              </li>
            ))}
          </ul>
        </section>

        <section
          aria-labelledby="numbers-title"
          className="flex flex-col gap-4"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2
              id="numbers-title"
              className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground"
            >
              Your numbers today
            </h2>
            <a
              href="#/boardroom"
              className="inline-flex min-h-[44px] items-center text-sm"
            >
              Try what-ifs in the Boardroom →
            </a>
          </div>
          <KpiRow refreshKey="welcome" />
        </section>
      </div>
    </main>
  );
}
