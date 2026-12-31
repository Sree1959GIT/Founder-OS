import { ArrowUpRight, Check, DoorOpen, FastForward, Focus, Hand, Mic, MicOff, PanelRightClose, PanelRightOpen, PanelsLeftRight, Radio, RotateCcw, Square, Undo2, Users, X } from "lucide-react";
import { useEffect, useRef, useState, type CSSProperties } from "react";

import { calledBy, Face, memberOf } from "@/components/boardroom/faces";
import { MicButton } from "@/components/chat/VoiceControls";
import { Pill } from "@/components/common";
import { Button } from "@/components/ui/button";
import { useThreads } from "@/hooks/useThreads";
import { fetchOpening, type DecisionFrame } from "@/lib/api";
import { unlockAudio } from "@/lib/audioUnlock";
import { agentsByType, caption, evidenceLine, figureClass, rosterSeats, seatPositions, seatSize, seatStatus, speakingId, teamSeats, useBoardroomRun, type SeatTone } from "@/lib/boardroom";
import { metricValue, money, prefillAsk, signedMonths, tableTopic } from "@/lib/format";
import { proposedFrame, runsAfter } from "@/lib/proposal";
import { latencyLine, type Charter, type PresenterCard } from "@/lib/voice";
import { useVoice } from "@/lib/voiceContext";
import { decisionQuestion, teamOf, useWorkspace, type AgentView, type RunView } from "@/lib/workspace";
import { cn } from "@/lib/utils";

interface Seat {
  id: string;
  type: string;
  name: string;
  status: { text: string; tone: SeatTone };
  title?: string;
}

const TONE_CLASS: Record<SeatTone, string> = {
  done: "text-ok",
  working: "text-signal-soft",
  next: "text-muted-foreground",
  slow: "text-signal-soft",
  switched: "text-info",
  failed: "text-danger",
  idle: "text-muted-foreground",
};

/** M7g-1: while the team is being introduced, a face takes its seat when its introduction begins. */
export interface IntroState {
  introTeam: string[];
  joined: string[];
  introducing: boolean;
}

function seatsOf(
  run: RunView | null,
  decision: RunView | null,
  roster: string[] | null | undefined,
  voiceSpeaking: boolean,
  intro?: IntroState,
): { seats: Seat[]; speaking: string | null } {
  // B1b (design part 3): "Meet the team" is seated by the record too: each face comes with the first line of its own
  // introduction (the line carries the record's seats). The screen has no intro seating of its own.
  void intro;
  return seatsAll(run, decision, roster, voiceSpeaking);
}

function seatsAll(
  run: RunView | null,
  decision: RunView | null,
  roster: string[] | null | undefined,
  voiceSpeaking: boolean,
): { seats: Seat[]; speaking: string | null } {
  const agents: AgentView[] = teamOf(run);
  const speaking = speakingId(run, agents, voiceSpeaking);
  const host: Seat = {
    id: "advisor",
    type: "advisor",
    name: "Advisor",
    status: speaking === "advisor" ? { text: "speaking", tone: "working" } : { text: "host", tone: "idle" },
  };
  const inMeeting = Array.isArray(roster);
  // B1 (design part 1): the seats are the situation record's, drawn exactly (a proposed team, a one-to-one, a meeting's
  // roster, the memo table, or the room at rest); the screen has no seat logic of its own. Older backends only: the
  // proposed team before it is agreed.
  const team = teamSeats(run?.proposedTeam ?? []);
  const proposed = roster === undefined && !agents.length && team.length >= 2 ? team : [];
  if (proposed.length) {
    const status = run?.awaitingApproval ? { text: "needs your OK", tone: "next" as SeatTone } : { text: "next", tone: "next" as SeatTone };
    return { speaking, seats: [host, ...proposed.map((a) => ({ id: a.type, type: a.type, name: a.name, status }))] };
  }
  // MEETING_SPEC §11.15 (F79): the seats are the floor's roster (in a meeting) or the full roster (outside one), never
  // the run that is speaking; the runs only give each seat its status.
  const cards = agentsByType(inMeeting ? [decision, run] : [run]);
  const seats = rosterSeats(roster).map((type): Seat => {
    const card = cards.get(type);
    return {
      id: type,
      type,
      name: card?.name ?? memberOf(type).name,
      status: card ? seatStatus(card) : { text: "", tone: "idle" },
      title: card ? card.fallback || (card.slowReason ? `Slow: ${card.slowReason}` : undefined) : undefined,
    };
  });
  return { speaking, seats: [host, ...seats] };
}

/** F146 (9 Dec): how long the "Switching to …" badge stays by the Advisor's face. */
export const SWITCH_BADGE_MS = 4000;

/** F146: the latest model switch, while it is under 4 s old (then nothing). */
function useSwitchBadge(): string | null {
  const { state } = useWorkspace();
  const switching = state.switching;
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!switching) return;
    setNow(Date.now());
    window.dispatchEvent(new Event("founderos:health")); // B1e item 5: the header names the new model at once
    const left = switching.at + SWITCH_BADGE_MS - Date.now();
    if (left <= 0) return;
    const timer = setTimeout(() => setNow(Date.now()), left);
    return () => clearTimeout(timer);
  }, [switching]);
  return switching && now - switching.at < SWITCH_BADGE_MS ? switching.text : null;
}

/** F146: "Switching to <row>" flashes next to the Advisor's face; nothing is said. */
function SwitchBadge() {
  const text = useSwitchBadge();
  if (!text) return null;
  return (
    <span role="status" className="rounded-full border border-attention-border bg-attention px-2 py-0.5 text-[11px] leading-4 text-foreground [overflow-wrap:anywhere]" data-testid="switch-badge">
      {text}
    </span>
  );
}

/**
 * One seat (founder F25, F27): the face in its own colour is a button ("Talk to …"); under it a name tag filled with
 * the agent's colour, its status, and while its voice speaks a "Speaking" tag with a Stop button.
 */
function SeatView({ seat, speaking, voiceSpeaking, size = 56, order = 0 }: { seat: Seat; speaking: boolean; voiceSpeaking: boolean; size?: number; order?: number }) {
  const voice = useVoice();
  const color = memberOf(seat.type).color;
  // Talked to by agent type: a proposed seat and the working agent that replaces it are the same face.
  // B3-fix4 B6: the Advisor's face is "talked to" while hands-free is on with no other agent chosen
  const talking =
    voice.talkingTo?.id === seat.type ||
    (seat.type === "advisor" && !voice.talkingTo && voice.on && voice.mode === "duplex");
  return (
    <div
      className="rise flex w-[124px] flex-col items-center gap-1 text-center"
      style={{ animationDelay: `${Math.min(order, 8) * 120}ms` }}
      data-testid="seat"
      data-type={seat.type}
      title={seat.title}
    >
      <button
        type="button"
        aria-label={talking ? `Stop talking to ${seat.name}` : `Talk to ${seat.name}`}
        aria-pressed={talking}
        onClick={() => void voice.talkTo(seat.type, seat.name)}
        className={cn(
          "rounded-full p-1 transition-shadow",
          talking ? "shadow-[0_0_0_3px_var(--seat)]" : "shadow-[0_0_0_2px_var(--seat-soft)] hover:shadow-[0_0_0_3px_var(--seat)]",
        )}
        style={{ "--seat": color, "--seat-soft": `${color}66` } as CSSProperties}
        data-testid="seat-face"
      >
        <Face type={seat.type} size={size} speaking={speaking} glow={`${color}99`} />
      </button>
      {(voice.hands ?? []).includes(seat.type) ? (
        <span role="img" aria-label={`${seat.name} has a hand raised`} title={`${seat.name} has a point`} className="-mt-5 ml-12 rounded-full bg-card px-1 text-[16px] leading-6 shadow" data-testid="raised-hand">
          ✋
        </span>
      ) : null}
      <span
        className="max-w-full rounded-full px-2 text-[12px] font-semibold leading-5 text-ink [overflow-wrap:anywhere]"
        style={{ backgroundColor: color }}
        data-testid="seat-name"
      >
        {seat.name}
      </span>
      {memberOf(seat.type).first ? (
        <span className="text-[11px] font-semibold leading-4 text-muted-foreground" data-testid="seat-first">
          {memberOf(seat.type).first}
        </span>
      ) : null}
      {seat.type === "advisor" ? <SwitchBadge /> : null}
      {voiceSpeaking ? (
        <span className="inline-flex items-center gap-1 rounded-full bg-signal py-0.5 pl-2 pr-0.5 text-[11px] font-bold uppercase tracking-[0.08em] text-on-signal" data-testid="speaking-tag">
          Speaking
          <button
            type="button"
            onClick={voice.skip}
            aria-label={`Skip what ${seat.name} is saying (Esc)`}
            title="Skip this line (Esc). The team keeps working."
            className="inline-flex h-7 w-7 items-center justify-center rounded-full bg-ink text-paper"
          >
            <Square aria-hidden="true" className="h-3 w-3 fill-current" />
          </button>
        </span>
      ) : voice.thinking?.[seat.type] ? (
        // B2 A2: the owner asked this agent: its seat says it is working on the answer (never a spoken holding line)
        <span className={cn("rounded-md bg-card/90 px-1.5 text-[11px] leading-4", TONE_CLASS.working)} data-testid="seat-status" data-thinking={voice.thinking[seat.type]}>
          {voice.thinking[seat.type] === "slow" ? "still thinking…" : "thinking…"}
        </span>
      ) : (
        seat.status.text ? (
          <span className={cn("rounded-md bg-card/90 px-1.5 text-[11px] leading-4", TONE_CLASS[seat.status.tone])} data-testid="seat-status">
            {seat.status.text}
          </span>
        ) : null
      )}
    </div>
  );
}

/**
 * MEETING_SPEC §11.18 (F81): while an agent speaks in a meeting, a card beside its face shows what it presents: its
 * figures exactly as the engine gave them (formatted here, never computed), their source and up to three key points.
 * It is in step with the voice: shown while the line is heard, and it fades when the line ends.
 */
function usePresenter(seats: Seat[], speaking: string | null): { card: PresenterCard | null; shown: boolean } {
  const voice = useVoice();
  const live = voice.presenting && speaking === voice.presenting.speaker && seats.some((s) => s.id === voice.presenting?.speaker) ? voice.presenting : null;
  // The last card stays mounted for its fade-out.
  const [last, setLast] = useState<PresenterCard | null>(null);
  useEffect(() => {
    if (live) setLast(live);
  }, [live]);
  return { card: live ?? last, shown: Boolean(live) };
}

export function PresenterCardView({ card, shown, className, style }: { card: PresenterCard; shown: boolean; className?: string; style?: CSSProperties }) {
  const key = card.figures[0];
  return (
    <aside
      aria-label={`${card.title || memberOf(card.speaker).name} is presenting`}
      aria-hidden={!shown}
      className={cn(
        "w-[248px] rounded-2xl border border-border-strong bg-card p-3 text-left shadow-[0_18px_40px_-18px_rgba(0,0,0,0.6)] transition-opacity duration-300",
        shown ? "opacity-100" : "pointer-events-none opacity-0",
        className,
      )}
      style={{ borderTop: `3px solid ${memberOf(card.speaker).color}`, ...style }}
      data-testid="presenter-card"
      data-shown={shown ? "true" : "false"}
      data-speaker={card.speaker}
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground">{card.title || memberOf(card.speaker).name}</p>
      {card.headline ? (
        // §11.34 (F109), §11.41: a small slide: the headline, the key figure (exact, from the engine), 3–5 short points.
        <p className="mt-1 line-clamp-2 text-[14px] font-semibold leading-snug text-foreground" data-testid="presenter-headline">
          {card.headline}
        </p>
      ) : null}
      {key ? (
        <dl className="mt-1.5" data-testid="presenter-figures">
          <dt className="text-[12px] text-muted-foreground">{key.label}</dt>
          <dd className="num whitespace-nowrap text-[22px] font-semibold leading-tight text-foreground">{metricValue(key.value, key.unit)}</dd>
        </dl>
      ) : null}
      {card.points.length ? (
        <ul className="mt-2 flex list-disc flex-col gap-1 pl-4 text-[12.5px] leading-snug text-foreground" data-testid="presenter-points">
          {card.points.slice(0, 5).map((point) => (
            <li key={point}>{point}</li>
          ))}
        </ul>
      ) : null}
      {card.source ? (
        <p className="mt-2 text-[11px] text-muted-foreground" data-testid="presenter-source">
          Source: {card.source}
        </p>
      ) : null}
    </aside>
  );
}

/** Desktop: the oval glass table with the topic in the middle and one seat per agent around it (founder F25). */
function Table({ question, seats, speaking, voiceSeat }: { question: string; seats: Seat[]; speaking: string | null; voiceSeat: string | null }) {
  const presenter = usePresenter(seats, speaking);
  const { handUp } = useVoice();
  const at = presenter.card ? seats.findIndex((s) => s.id === presenter.card?.speaker) : -1;
  const places = seatPositions(seats.length);
  const size = seatSize(seats.length);
  return (
    <section aria-label="The boardroom table" className="relative h-[440px] w-full xl:h-[470px]" data-testid="boardroom-table" data-seats={seats.length}>
      <div className="glass absolute inset-x-[17%] inset-y-[24%] flex items-center justify-center rounded-[50%] px-[7%] shadow-[inset_0_1px_0_rgba(255,255,255,0.12),0_30px_80px_-30px_rgba(0,0,0,0.8)]">
        <div className="max-w-full rounded-2xl bg-card/85 px-5 py-3 text-center">
          <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-muted-foreground">On the table</p>
          <h1 className="display line-clamp-2 text-[24px] leading-tight text-foreground xl:text-[30px]" data-testid="table-topic">
            {question}
          </h1>
        </div>
      </div>
      <ul className="contents" aria-label="Who is at the table">
        {seats.map((seat, i) => {
          const place = places[i] ?? { left: 50, top: 50 };
          return (
            <li key={seat.id} className="absolute -translate-x-1/2 -translate-y-1/2" style={{ left: `${place.left}%`, top: `${place.top}%` }}>
              <SeatView seat={seat} speaking={speaking === seat.id} voiceSpeaking={voiceSeat === seat.id} size={size} order={i} />
            </li>
          );
        })}
      </ul>
      {handUp ? (
        // §11.35: the owner's place, at the near edge of the table, with the hand up until the Advisor gives the floor.
        <p
          className="absolute bottom-1 left-2 z-20 flex items-center gap-1.5 rounded-full border border-signal bg-card px-3 py-1.5 text-[13px] font-semibold text-foreground"
          data-testid="owner-hand"
        >
          <span aria-hidden="true">✋</span> You have your hand up
        </p>
      ) : null}
      {presenter.card && at >= 0 ? (
        // Beside the face, on the side towards the middle of the table.
        <PresenterCardView
          card={presenter.card}
          shown={presenter.shown}
          className="absolute z-20 -translate-y-1/2"
          style={
            (places[at]?.left ?? 50) >= 50
              ? { right: `calc(${100 - (places[at]?.left ?? 50)}% + ${size / 2 + 12}px)`, top: `${places[at]?.top ?? 50}%` }
              : { left: `calc(${places[at]?.left ?? 50}% + ${size / 2 + 12}px)`, top: `${places[at]?.top ?? 50}%` }
          }
        />
      ) : null}
    </section>
  );
}

/** Phone, or a narrow centre (founder F26): the topic, a "Speaking now" card and a strip of the other faces. */
function PhoneStage({ question, seats, speaking, voiceSeat, line }: { question: string; seats: Seat[]; speaking: string | null; voiceSeat: string | null; line: string }) {
  const now = seats.find((s) => s.id === speaking) ?? seats[0];
  const others = seats.filter((s) => s !== now);
  return (
    <section aria-label="The boardroom" className="flex flex-col gap-3" data-testid="phone-stage">
      <h1 className="display rounded-2xl bg-card px-4 py-3 text-[26px] leading-tight" data-testid="table-topic">
        {question}
      </h1>
      {now ? (
        <div className="glass flex items-center gap-3 rounded-2xl p-3">
          <SeatView seat={now} speaking={speaking === now.id} voiceSpeaking={voiceSeat === now.id} size={56} />
          <div className="min-w-0 flex-1 rounded-xl bg-card px-3 py-2">
            <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-signal-soft">{speaking ? "Speaking now" : "At the table"} · {now.name}</p>
            <p className="line-clamp-3 text-[14px] leading-snug text-foreground" aria-live="polite">
              {line || now.status.text}
            </p>
          </div>
        </div>
      ) : null}
      <PhonePresenter seats={seats} speaking={speaking} />
      <PhoneVoiceNotice />
      {others.length ? (
        <ul className="-mx-4 flex snap-x gap-1 overflow-x-auto px-4 pb-1" aria-label="Who is at the table">
          {others.map((seat) => (
            <li key={seat.id} className="snap-start">
              <SeatView seat={seat} speaking={speaking === seat.id} voiceSpeaking={voiceSeat === seat.id} size={48} />
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

/** §11.18 on the phone: the card sits under the "Speaking now" face. */
function PhonePresenter({ seats, speaking }: { seats: Seat[]; speaking: string | null }) {
  const presenter = usePresenter(seats, speaking);
  return presenter.card && presenter.shown ? <PresenterCardView card={presenter.card} shown className="w-full" /> : null;
}

/** The voice's own message (a blocked mic, "Didn't catch that", "Did you say…?"), on desktop and on the phone. */
function voiceNotice(voice: ReturnType<typeof useVoice>): string {
  if (voice.error) return voice.error;
  if (voice.missed && !voice.heard) return "Didn't catch that. Say it again.";
  if (voice.unsure && !voice.heard) return `Did you say “${voice.unsure}”? Say yes, or say it again.`;
  return "";
}

function PhoneVoiceNotice() {
  const voice = useVoice();
  const notice = voiceNotice(voice);
  if (!notice && !voice.talkingTo) return null;
  return (
    <p role={voice.error ? "alert" : "status"} className={cn("rounded-xl bg-card px-3 py-2 text-[13px]", voice.error ? "text-danger" : "text-foreground")} data-testid="phone-voice-notice">
      {notice || `Talking to ${voice.talkingTo?.name ?? "the team"}`}
    </p>
  );
}

/**
 * The LIVE caption bar (founder F27): what is being said and who the member is talking to. Voice starts on the faces
 * (no "Start voice" button here); while voice is on, Mute (M) and Voice off. Neither stops the team.
 */
/** M7g-1: the team's faces, always visible in the LIVE bar (desktop and phone), the speaker highlighted. */
function FaceStrip({ seats, speaking }: { seats: Seat[]; speaking: string | null }) {
  return (
    <ul className="flex shrink-0 items-center -space-x-1" aria-label="The team" data-testid="face-strip">
      {seats.map((seat) => {
        const now = seat.id === speaking;
        return (
          <li key={seat.id} title={now ? `${seat.name} is speaking` : seat.name} data-speaking={now ? "true" : undefined} className={cn("rounded-full", now ? "z-10 ring-2 ring-signal" : "opacity-80")}>
            <Face type={seat.type} size={now ? 28 : 22} speaking={now} />
            <span className="sr-only">{now ? `${seat.name}, speaking` : seat.name}</span>
          </li>
        );
      })}
    </ul>
  );
}

function FigureCell({ text }: { text: string }) {
  return (
    <dd className={figureClass(text)} title={text}>
      {text}
    </dd>
  );
}

/** M7g-2b (F50): the button says what the founder would say. With voice on, the answer is spoken too. */
export const CLOSE_WORDS = "Close the meeting.";
/** F58: how long Close meeting ignores another press. */
export const CLOSE_HOLD_MS = 15000;

function CaptionBar({ line, who, seats, speaking, canClose }: { line: string; who: "you" | "advisor"; seats: Seat[]; speaking: string | null; canClose: boolean }) {
  const voice = useVoice();
  const { send } = useWorkspace();
  // F58 (founder re-test 4 Dec): one press closes. Pressed again while she sums up, it is ignored (here, and by the
  // lane while it waits for "memo or keep open").
  const closedAt = useRef(0);
  const [closing, setClosing] = useState(false);
  useEffect(() => {
    if (!closing) return;
    const timer = window.setTimeout(() => setClosing(false), CLOSE_HOLD_MS);
    return () => window.clearTimeout(timer);
  }, [closing]);
  const closeMeeting = () => {
    const now = Date.now();
    if (now - closedAt.current < CLOSE_HOLD_MS) return;
    closedAt.current = now;
    setClosing(true);
    if (!voice.sendText(CLOSE_WORDS)) void send(CLOSE_WORDS);
  };
  const notice = voiceNotice(voice) || voice.note;
  const lead = voice.talkingTo ? `Talking to ${voice.talkingTo.name}` : voice.on ? (voice.mode === "ptt" ? "Hold Space to talk" : "Listening") : "Tap a face to talk";
  return (
    <div className="sticky bottom-[96px] z-20 flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-2xl border border-border-strong bg-card px-3 py-2 shadow-xl md:bottom-3 md:px-4 md:py-2.5" data-testid="caption-bar">
      <span
        className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-signal px-2 py-0.5 text-[11px] font-bold tracking-[0.1em] text-on-signal"
        title={voice.turn || voice.barge ? `Last turn, measured on the backend: ${latencyLine(voice.turn, voice.barge)}` : undefined}
        data-testid="live-pill"
      >
        <Radio aria-hidden="true" className="h-3 w-3" />
        LIVE
      </span>
      <FaceStrip seats={seats} speaking={speaking} />
      <span className="hidden shrink-0 text-[13px] font-semibold text-signal-soft md:inline" data-testid="talking-to">
        {lead}
      </span>
      {voice.costAsk ? (
        <Button type="button" className="h-11 gap-1.5 rounded-full bg-signal text-on-signal ring-2 ring-signal-soft" title={voice.costAsk} onClick={voice.continueSpend} data-testid="continue-spend">
          <Check aria-hidden="true" className="h-4 w-4" />
          Continue
        </Button>
      ) : null}
      <p className="min-w-[12rem] flex-1 text-[14px] text-foreground" aria-live="polite" title={line}>
        {notice ? (
          <span role={voice.error ? "alert" : undefined} className={voice.error ? "text-danger" : "text-muted-foreground"}>
            {notice}
          </span>
        ) : line ? (
          <span className="line-clamp-2">
            <span className="text-muted-foreground" data-testid="caption-speaker">
              {who === "you" ? "You: " : `${voice.on ? calledBy(voice.speaker.id, voice.speaker.name) : calledBy("advisor")}: `}
            </span>
            {line}
          </span>
        ) : (
          <span className="text-muted-foreground">The team's words appear here as they talk.</span>
        )}
      </p>
      <div className="flex shrink-0 flex-wrap items-center gap-1.5">
        <Button
          type="button"
          className="h-11 gap-1.5 rounded-full"
          title="Ask for the floor (Space while someone speaks). The speaker pauses and carries on after you."
          onClick={() => void voice.joinIn()}
          data-testid="join-in"
        >
          <Hand aria-hidden="true" className="h-4 w-4" />
          Join in
        </Button>
        <Button
          type="button"
          variant="outline"
          className={cn("h-11 gap-1.5 rounded-full", voice.handUp && "ring-2 ring-signal-soft")}
          title="Raise your hand: the speaker finishes the sentence, then the Advisor gives you the floor."
          aria-pressed={voice.handUp}
          onClick={() => void voice.raiseHand()}
          data-testid="raise-hand"
        >
          <span aria-hidden="true">✋</span>
          Raise hand
        </Button>
        {voice.introducing ? (
          <Button type="button" variant="outline" className="h-11 gap-1.5 rounded-full" onClick={voice.skipIntro} data-testid="skip-intro">
            <FastForward aria-hidden="true" className="h-4 w-4" />
            Skip intro
          </Button>
        ) : voice.introLeft.length ? (
          <>
            <Button type="button" variant="outline" className="h-11 gap-1.5 rounded-full" title="Introduce the advisors not met yet" onClick={() => void voice.continueIntros()} data-testid="continue-intros">
              <Users aria-hidden="true" className="h-4 w-4" />
              Continue the intros
            </Button>
            <Button type="button" variant="ghost" size="sm" className="min-h-[44px] gap-1 rounded-full text-[12px] text-muted-foreground" onClick={() => void voice.meetTeam()} data-testid="intros-from-start">
              <RotateCcw aria-hidden="true" className="h-3.5 w-3.5" />
              From the beginning
            </Button>
          </>
        ) : (
          <Button type="button" variant="ghost" className="h-11 gap-1.5 rounded-full" title="Each advisor says who they are" onClick={() => void voice.meetTeam()} data-testid="meet-team-again">
            <Users aria-hidden="true" className="h-4 w-4" />
            Meet the team again
          </Button>
        )}
        {voice.kept && !canClose ? (
          <Button type="button" className="h-11 gap-1.5 rounded-full" title={voice.kept.objective ? `Pick up: ${voice.kept.objective}` : "Pick up where we left off"} onClick={voice.continueMeeting} data-testid="continue-meeting">
            <ArrowUpRight aria-hidden="true" className="h-4 w-4" />
            Continue the meeting
          </Button>
        ) : null}
        {canClose ? (
          <Button type="button" variant="ghost" className="h-11 gap-1.5 rounded-full" title="Sum up, then the memo or keep it open for later" onClick={closeMeeting} disabled={closing} aria-disabled={closing} data-testid="close-meeting">
            <DoorOpen aria-hidden="true" className="h-4 w-4" />
            Close meeting
          </Button>
        ) : null}
      </div>
      {voice.on ? (
        <div className="flex shrink-0 items-center gap-1.5">
          {/* B3-fix4 B6: hands-free or hold to talk, in words. F31: Mute is in the top bar, on every page */}
          <span
            className={cn(
              "inline-flex h-11 items-center gap-1.5 rounded-full border px-3 text-[13px] font-semibold",
              voice.mode === "duplex" && !voice.muted ? "border-signal bg-signal text-on-signal" : "border-border-strong text-foreground",
            )}
            aria-live="polite"
            data-testid="voice-mode"
          >
            {voice.muted ? <MicOff aria-hidden="true" className="h-4 w-4" /> : <Mic aria-hidden="true" className="h-4 w-4" />}
            {voice.muted ? "Muted" : voice.mode === "duplex" ? "Listening" : "Hold to talk"}
          </span>
          <Button type="button" variant="ghost" className="h-11 rounded-full" title="End the voice. The team keeps working." onClick={voice.disconnect}>
            Voice off
          </Button>
        </div>
      ) : null}
    </div>
  );
}

/** The Advisor's opening for an empty Boardroom ("Good afternoon, Sreedhar. …"), from the member's local hour. */
function useOpening(empty: boolean): string {
  const [text, setText] = useState("");
  useEffect(() => {
    if (!empty) return;
    let live = true;
    fetchOpening(new Date().getHours(), "boardroom")
      .then((o) => live && setText(o.ask_name ? `${o.text} Tap my face to tell me, or add your name in Settings → You.` : o.text))
      .catch(() => undefined); // the backend is down: the caption keeps its own placeholder
    return () => {
      live = false;
    };
  }, [empty]);
  return empty ? text : "";
}

/** Below this width the centre shows the phone-style stage instead of the table (founder F26). */
export const TABLE_MIN = 640;

/** The centre's own width (ResizeObserver); 0 where it cannot be measured (tests), which counts as wide. */
function useOwnWidth(): [React.RefObject<HTMLElement>, number] {
  const ref = useRef<HTMLElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => setWidth(entries[0]?.contentRect.width ?? 0));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

/** The centre of the Boardroom (table, or the phone-style stage) and its caption bar wrap the existing canvas cards. */
export function BoardroomStage({ children, focus }: { children: React.ReactNode; focus?: { on: boolean; toggle: () => void } }) {
  const { state } = useWorkspace();
  const voice = useVoice();
  const { run, decision } = useBoardroomRun();
  const intro: IntroState = { introTeam: voice.introTeam, joined: voice.joined, introducing: voice.introducing };
  const voiceSpeaking = voice.voice === "speaking";
  // B1 (design part 1, part 8 b): the seats are exactly the situation record's, sent with every outcome, lane event and
  // (for an agent joining) the line that announces it. No seat logic here: no "full roster after close", no speaker
  // seated because it speaks. (An older backend that sends none: the full roster.)
  const closed = Boolean(state.meetingClosed);
  const all = seatsOf(run, decision, state.seats, voiceSpeaking, intro);
  const seats = all.seats;
  // M7g-1: the voice speaks as whoever says the line: its "Speaking" tag and stop sit under that face. MEETING_SPEC
  // §11.36 (F111): an agent who speaks always has its own seat; the Advisor's face is never lit for another agent's line.
  const speakerSeat = seats.find((s) => s.type === voice.speaker.id)?.id ?? (voice.speaker.id === "advisor" ? "advisor" : null);
  const introduced = intro.introducing ? seats.find((s) => s.type === voice.joined[voice.joined.length - 1])?.id : undefined;
  const voiceSeat = voiceSpeaking ? speakerSeat : null;
  // MEETING_SPEC §11.4: a face is highlighted only while its line is heard (playback), never while one is prepared.
  const speaking = voiceSpeaking ? (voice.speaker.id === "advisor" && introduced ? introduced : speakerSeat) : null;
  // M7g-1 (brief item 2): entering with nothing open, only the Advisor is at the table and greets the member.
  const opening = useOpening(!run);
  const { on: voiceOn, greet } = voice;
  useEffect(() => {
    if (!run && voiceOn) greet("boardroom"); // M7g-2a: once per conversation; met on Home, she is already seated
  }, [run, voiceOn, greet]);
  const shown = decision ?? run;
  // F34 (31 Dec: an empty table and no hint): no meeting is open and no team is at work
  const working = Boolean(run && (run.status === "running" || run.awaitingApproval));
  const idle = !(state.seats ?? []).length && !working && !voice.introducing;
  // Founder F24, F28: the topic of the newest decision question ("Dubai office"); small talk never changes it.
  // F179 (fix round 11): with no decision run on screen, the decision a one-to-one carries (from the backend).
  // F32: with a meeting open, its own topic and no other
  const meeting = state.openMeeting ?? null;
  const question = meeting
    ? tableTopic(decision ? { message: meeting.question || decision.message, subject: decision.frame?.subject } : { message: meeting.topic }, null)
    : tableTopic(
        decision
          ? { message: decisionQuestion(Object.values(state.runs)) ?? decision.message, subject: decision.frame?.subject }
          : state.topic
            ? { message: state.topic }
            : null,
        run ? { message: run.message, isDecision: run === decision } : null,
      );
  const said = caption(state.turns, voice.saying, voice.heard) ?? (!run && opening ? { who: "advisor" as const, text: opening } : null);
  const [ref, width] = useOwnWidth();
  const compact = width > 0 && width < TABLE_MIN;
  return (
    <main
      ref={ref}
      className="relative order-1 flex min-w-0 flex-[999_1_0%] flex-col gap-4 px-4 py-4 md:order-none md:px-6"
      data-testid="boardroom"
      data-voice-keys=""
      data-compact={compact ? "true" : undefined}
    >
      {focus ? (
        <div className="hidden justify-end md:flex">
          <Button type="button" variant="outline" size="sm" className="min-h-[44px] gap-1.5 rounded-full" aria-pressed={focus.on} onClick={focus.toggle} data-testid="focus-team">
            {focus.on ? <PanelsLeftRight aria-hidden="true" className="h-4 w-4" /> : <Focus aria-hidden="true" className="h-4 w-4" />}
            {focus.on ? "Show panels" : "Focus on the team"}
          </Button>
        </div>
      ) : null}
      {compact ? null : (
        <div className="hidden md:block">
          <Table question={question} seats={seats} speaking={speaking} voiceSeat={voiceSeat} />
        </div>
      )}
      <div className={compact ? "" : "md:hidden"}>
        <PhoneStage question={question} seats={seats} speaking={speaking} voiceSeat={voiceSeat} line={said?.text ?? ""} />
      </div>
      {idle ? <NoMeeting /> : null}
      {/* §11.7: the meeting charter stays on screen while the meeting is open. */}
      {voice.charter && !closed ? <CharterCard charter={voice.charter} /> : null}
      <OptionsPanel phone />
      {shown?.reversibility || shown?.result?.memo?.review_date ? (
        <div className="flex flex-wrap gap-2">
          {shown?.reversibility === "one_way" ? <Pill tone="amber">One-way door · full analysis</Pill> : null}
          {shown?.reversibility === "two_way" ? <Pill tone="info">Two-way door · light analysis</Pill> : null}
          {shown?.result?.memo?.review_date ? (
            <Pill>
              Review on <span className="num">{shown.result.memo.review_date}</span>
            </Pill>
          ) : null}
        </div>
      ) : null}
      {children}
      <CaptionBar line={said?.text ?? ""} who={said?.who ?? "advisor"} seats={seats} speaking={speaking} canClose={Boolean(run) && !closed} />
    </main>
  );
}

/** B4-fix3 F34 (31 Dec): nothing at the table: say so, and offer the discussion he had open last. */
export function NoMeeting() {
  const { openThread, dispatch } = useWorkspace();
  const voice = useVoice();
  const threads = useThreads(voice.kept);
  const [opening, setOpening] = useState(false);
  useEffect(() => {
    if (!opening) return;
    const timer = window.setTimeout(() => setOpening(false), 20_000);
    return () => window.clearTimeout(timer);
  }, [opening]);
  const last = threads.find((t) => t.status === "open" || t.status === "kept" || t.status === "proposed");
  return (
    <section aria-label="No meeting open" className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border bg-card px-4 py-3" data-testid="no-meeting">
      <p className="text-[15px]">
        <span className="font-semibold">No meeting open.</span> {last ? `Continue ${last.title}?` : "Ask the Advisor a question on Home to start one."}
      </p>
      {last ? (
        <Button
          type="button"
          className="h-11 rounded-full"
          disabled={opening}
          onClick={() => {
            setOpening(true);
            unlockAudio();
            dispatch({ type: "error", error: null });
            if (!voice.openThread(last.id)) void openThread(last.id, last.title);
          }}
          data-testid="continue-last"
        >
          {opening ? "Opening…" : `Continue ${last.title}`}
        </Button>
      ) : (
        <a href="#/" className="inline-flex h-11 items-center rounded-full border border-border-strong px-4 text-[13px] font-semibold hover:bg-accent hover:no-underline">
          Go to Home
        </a>
      )}
    </section>
  );
}

/** MEETING_SPEC §2: the charter the Advisor set when the meeting opened, on a solid panel. She uses it to keep the
 * talk on track; the time box is a guide, never a limit. */
export function CharterCard({ charter }: { charter: Charter }) {
  return (
    <section aria-label="Meeting charter" className="flex flex-col gap-2 rounded-2xl border border-border bg-card px-4 py-3" data-testid="charter">
      <h2 className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">Meeting charter</h2>
      <p className="text-[15px] font-semibold leading-snug" data-testid="charter-objective">
        {charter.objective}
      </p>
      <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-[13px] sm:grid-cols-[auto_1fr]">
        <dt className="text-muted-foreground">Decision type</dt>
        <dd>{charter.decision_type}</dd>
        <dt className="text-muted-foreground">Done when</dt>
        <dd>{charter.done_when}</dd>
        <dt className="text-muted-foreground">Time box</dt>
        <dd>{charter.time_box} (a guide, never a limit)</dd>
        {charter.constraints.length > 0 ? (
          <>
            <dt className="text-muted-foreground">Goals and limits</dt>
            <dd>{charter.constraints.join(" · ")}</dd>
          </>
        ) : null}
      </dl>
    </section>
  );
}

function useSetAside(): [Set<string>, (name: string) => void] {
  const [aside, setAside] = useState<Set<string>>(new Set());
  const toggle = (name: string) =>
    setAside((s) => {
      const next = new Set(s);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  return [aside, toggle];
}

/** "Go with X": the Advisor has the Memo Writer write it up (the member still decides in the memo). */
const acceptText = (option: string) => `Go with "${option}": write the decision memo.`;

export function OptionsPanel({
  width,
  phone = false,
  collapsed = false,
  onToggle,
}: {
  width?: number;
  phone?: boolean;
  /** Founder F26: the right panel folds to a narrow strip, like the Advisor panel. */
  collapsed?: boolean;
  onToggle?: () => void;
}) {
  const { state, send } = useWorkspace();
  const { decision } = useBoardroomRun();
  const [aside, toggleAside] = useSetAside();
  const frame: DecisionFrame | null = decision?.frame ? proposedFrame(decision.frame, runsAfter(decision, Object.values(state.runs))) : null;
  const currency = frame?.currency || frame?.cost_model?.currency || "USD";
  const evidence = evidenceLine(decision);
  if (!phone && collapsed) {
    return (
      <aside aria-label="Options so far (folded)" className="hidden w-11 shrink-0 flex-col items-center gap-2 bg-card py-3 lg:sticky lg:top-0 lg:flex lg:h-[calc(100vh-61px)]" data-testid="options-folded">
        <Button type="button" variant="ghost" size="icon" className="h-11 w-11" aria-label="Show the options panel" title="Show the options" onClick={onToggle}>
          <PanelRightOpen aria-hidden="true" className="h-4 w-4" />
        </Button>
        <span className="text-[11px] font-semibold uppercase tracking-[0.12em] text-muted-foreground [writing-mode:vertical-rl]">Options</span>
      </aside>
    );
  }
  return (
    <aside
      aria-label={phone ? "Options so far (phone)" : "Options so far"}
      style={width !== undefined ? ({ "--options-w": `${width}px` } as CSSProperties) : undefined}
      className={
        phone
          ? "flex flex-col gap-3 rounded-2xl bg-card p-4 lg:hidden"
          : "hidden w-[var(--options-w,340px)] shrink-0 flex-col gap-3 bg-card px-4 py-4 lg:sticky lg:top-0 lg:flex lg:h-[calc(100vh-61px)] lg:overflow-y-auto"
      }
      data-testid={phone ? "options-phone" : "options-panel"}
    >
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground">Options so far</h2>
        <span className="flex-1" />
        {evidence ? (
          <a href="#/activity" className="inline-flex items-center gap-1 text-xs" data-testid="evidence-link">
            {evidence}
            <ArrowUpRight aria-hidden="true" className="h-3 w-3" />
          </a>
        ) : null}
        {!phone && onToggle ? (
          <Button type="button" variant="ghost" size="icon" className="h-11 w-11 shrink-0" aria-label="Fold the options panel" title="Fold the options" onClick={onToggle}>
            <PanelRightClose aria-hidden="true" className="h-4 w-4" />
          </Button>
        ) : null}
      </div>
      {decision?.awaitingApproval ? (
        <a href="#/activity" className="rounded-xl border border-attention-border bg-attention p-3 text-[13px] text-signal-soft hover:no-underline">
          The team needs your OK before it starts.
        </a>
      ) : null}
      {!frame || frame.options.length === 0 ? (
        <p className="text-[13px] leading-relaxed text-muted-foreground">
          The options appear here as the team works, each with its cost and what it does to your runway.
        </p>
      ) : (
        <ul className="flex flex-col gap-2.5">
          {frame.options.map((option) => {
            const leading = option.name === frame.default_option;
            const setAside = aside.has(option.name);
            return (
              <li
                key={option.name}
                className={cn(
                  "flex flex-col gap-2 rounded-xl border p-3",
                  leading && !setAside ? "border-signal bg-attention" : "border-border bg-background",
                  setAside && "opacity-60",
                )}
                data-testid={leading ? "option-leading" : "option"}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span className={cn("text-[14px] font-semibold", setAside && "line-through")}>{option.name}</span>
                  {leading ? <Pill tone="amber">Leading</Pill> : null}
                  {setAside ? <Pill>Set aside</Pill> : null}
                </div>
                {option.modelled ? (
                  <dl className="grid grid-cols-[repeat(auto-fit,minmax(6.5rem,1fr))] gap-1 text-[11px] text-muted-foreground" data-testid="option-figures">
                    <div>
                      <dt>One-off</dt>
                      <FigureCell text={money(option.one_off, currency, 0)} />
                    </div>
                    <div>
                      <dt>A month</dt>
                      <FigureCell text={money(option.monthly, currency, 0)} />
                    </div>
                    <div>
                      <dt>Runway</dt>
                      <FigureCell text={signedMonths(option.runway_change_months)} />
                    </div>
                  </dl>
                ) : (
                  <p className="text-xs text-muted-foreground">Not priced yet</p>
                )}
                {option.trade_off ? <p className="text-xs leading-relaxed text-muted-foreground">{option.trade_off}</p> : null}
                <div className="flex flex-wrap gap-1.5">
                  <Button
                    type="button"
                    size="sm"
                    variant={leading ? "default" : "outline"}
                    className="min-h-[44px] gap-1 rounded-full"
                    disabled={setAside || state.sending}
                    onClick={() => void send(acceptText(option.name))}
                  >
                    <Check aria-hidden="true" className="h-3.5 w-3.5" />
                    Accept
                  </Button>
                  <Button type="button" size="sm" variant="outline" className="min-h-[44px] rounded-full" onClick={() => prefillAsk(`Tell me more about "${option.name}": `)}>
                    Ask more
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="min-h-[44px] gap-1 rounded-full"
                    aria-pressed={setAside}
                    onClick={() => toggleAside(option.name)}
                  >
                    {setAside ? <Undo2 aria-hidden="true" className="h-3.5 w-3.5" /> : <X aria-hidden="true" className="h-3.5 w-3.5" />}
                    {setAside ? "Undo" : "Reject"}
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}

/** Phone: a sticky bottom bar with "Accept…" for the leading option and a big "Hold to talk". */
export function PhoneBar() {
  const { state, send } = useWorkspace();
  const { decision } = useBoardroomRun();
  const leading = decision?.frame ? proposedFrame(decision.frame, runsAfter(decision, Object.values(state.runs))).default_option : "";
  return (
    <div className="print-hide fixed inset-x-0 bottom-0 z-40 flex items-center gap-2 border-t border-border-strong bg-card px-4 pb-[max(12px,env(safe-area-inset-bottom))] pt-3 md:hidden" data-testid="phone-bar">
      {leading ? (
        <Button type="button" className="h-14 min-w-0 flex-1 rounded-full text-[15px] font-semibold" disabled={state.sending} onClick={() => void send(acceptText(leading))}>
          <span className="truncate">Accept {leading}…</span>
        </Button>
      ) : (
        <span className="min-w-0 flex-1 text-[13px] text-muted-foreground">{memberOf("advisor").role}</span>
      )}
      <MicButton big label="Hold to talk" />
    </div>
  );
}
