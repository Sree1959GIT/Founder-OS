/**
 * The browser end of `/ws/voice` (PRD F5): microphone to 16 kHz mono int16 PCM through an AudioWorklet, and the
 * backend's 24 kHz int16 PCM played back gap-free. `pause` suspends playback at once, `interrupt` flushes it and
 * reports how long the flush took. Voice never blocks the canvas: everything here is optional and fails quietly.
 */

import { onHomeNow } from "@/hooks/useRoute";
import { Piano } from "@/lib/piano";
import { meetingQuiet, meetingSpeaks, onPlaying, playingKey } from "@/lib/player";
import type { TurnOutcome } from "@/lib/api";

export type VoiceMode = "ptt" | "duplex";
export type VoiceState = "off" | "connecting" | "idle" | "listening" | "thinking" | "speaking" | "interrupted" | "error";

export interface VoiceTurnMetric {
  id: string;
  text: string;
  stt_ms: number | null;
  turn_ms: number | null;
  first_audio_ms: number | null;
  first_audio_lane: string;
  first_answer_audio_ms: number | null;
  tts_first_ms: number | null;
}

export interface VoiceBargeIn {
  paused_ms: number | null;
  stopped_ms: number | null;
  client_flush_ms: number | null;
  verdict: string;
  by: string;
}

/** M7g-1: one spoken line, with who says it (the caption names the speaker) and the face an introduction is about. */
export interface VoiceLine {
  lane: string;
  text: string;
  speaker: string;
  name: string;
  intro: boolean;
  about: string | null;
  /** MEETING_SPEC §11.5: this agent raises a hand (✋ on its face) while the line is heard. */
  hand: string | null;
  /** §11.5: the Advisor gives this raised hand the floor with this line (its hand comes down). */
  gives: string | null;
  /** §11.18: what the speaker presents while this line is heard (beside its face). */
  card?: PresenterCard | null;
  /** B1 (part 8 d): the situation record's seats, shown as this line is heard (an agent joining with its announcement). */
  seats?: string[] | null;
  /** B4-fix1 F12: the line as the screen may have it already; `text` (the words said) takes its place. */
  shown?: string;
}

/** MEETING_SPEC §11.18 (F81): the presenter card. Figures exactly as the engine gave them; up to three key points. */
export interface PresenterCard {
  speaker: string;
  title: string;
  /** §11.34 (F109): the slide's one-line headline. */
  headline?: string;
  figures: { label: string; value: number; unit: string; as_of?: string }[];
  source: string;
  points: string[];
}

/** A card from the wire, or null when it is not one (a malformed card is never shown). */
export function presenterCard(raw: unknown): PresenterCard | null {
  if (!raw || typeof raw !== "object") return null;
  const c = raw as Record<string, unknown>;
  if (typeof c.speaker !== "string") return null;
  const figures = Array.isArray(c.figures)
    ? c.figures.flatMap((f) => {
        const x = f as Record<string, unknown>;
        return typeof x.value === "number" ? [{ label: String(x.label ?? ""), value: x.value, unit: String(x.unit ?? ""), as_of: String(x.as_of ?? "") }] : [];
      })
    : [];
  const points = Array.isArray(c.points) ? c.points.map(String).slice(0, 3) : [];
  const headline = typeof c.headline === "string" ? c.headline : "";
  if (!figures.length && !points.length && !headline) return null;
  return { speaker: c.speaker, title: String(c.title ?? ""), headline, figures: figures.slice(0, 3), source: String(c.source ?? ""), points };
}

/** §11.4: how long until a line arriving now is heard: the audio already queued plays first. */
export function heardIn(nextTime: number, currentTime: number, fallbackMs: number): number {
  if (nextTime <= 0) return Math.max(0, fallbackMs);
  return Math.max(0, Math.round((nextTime - currentTime) * 1000));
}

/** MEETING_SPEC §2: the meeting charter, set by the Advisor when the meeting opens and shown on screen. */
export interface Charter {
  objective: string;
  decision_type: string;
  done_when: string;
  time_box: string;
  depth: string;
  constraints: string[];
}

/** §11.25: Home is only the Advisor and the owner; the team is always met in the boardroom. */
export function toBoardroom(): void {
  if (typeof window === "undefined") return;
  if (["", "#", "#/"].includes(window.location.hash)) window.location.hash = "#/boardroom";
}

export interface VoiceHandlers {
  onState: (state: VoiceState) => void;
  onReady: (sessionId: string, status: Record<string, unknown>) => void;
  onPartial: (text: string) => void;
  onTranscript: (text: string) => void;
  /** Speech was heard but no words were made out: the founder is told, so a turn is never lost in silence. */
  onMissed: () => void;
  /** The recogniser was unsure of these words: they are read back ("Did you say ...?") before anything is done. */
  onUnsure: (text: string) => void;
  /** B4b (A9): the browser blocks sound until the first tap: her opening as text; it is said on that tap. */
  onOpening?: (text: string) => void;
  onTurn: (text: string, outcome: TurnOutcome) => void;
  onSay: (lane: string, text: string, line?: VoiceLine) => void;
  /** M7g-1: the Advisor gave the member the floor ("Yes, Sreedhar, go ahead."). */
  onJoinIn?: () => void;
  /** §11.35: the owner's hand is up (shown on the owner's place) or down (the Advisor gave the floor). */
  onHand?: (up: boolean) => void;
  /** MEETING_SPEC §2: the meeting opened with this charter. */
  onMeeting?: (charter: Charter, selected?: string) => void;
  /** §11.13: a meeting kept open in this workspace ("Continue the meeting"). */
  onKept?: (kept: { runId: string; objective: string }) => void;
  /** M7g-1: a bare "stop" or "quiet" stopped the speech (never the work). */
  onHushed?: (note: string) => void;
  /** M7g-1: the team being introduced, in order. */
  onMeet?: (team: string[]) => void;
  onIntroSkipped?: (left: string[]) => void;
  /** B2 A2: an agent the owner is waiting on: "thinking", "slow" (still thinking), or null (its answer is out). */
  onSeat?: (agent: string, status: string | null) => void;
  /** B2 part B: the agents with a raised hand, in order (the Advisor gives them the floor). */
  onHands?: (hands: string[]) => void;
  onTurnMetric: (metric: VoiceTurnMetric) => void;
  onBargeIn: (metric: VoiceBargeIn) => void;
  onLevel: (level: number) => void;
  onError: (message: string) => void;
}

const IN_RATE = 16000;
const OUT_RATE = 24000;

// Runs on the audio thread: downsample to 16 kHz, post 512-sample int16 frames (32 ms) and a level for the meter.
const WORKLET = `
class Capture extends AudioWorkletProcessor {
  constructor() { super(); this.ratio = sampleRate / ${IN_RATE}; this.acc = []; this.pos = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    let sum = 0;
    for (let i = 0; i < ch.length; i++) sum += ch[i] * ch[i];
    while (this.pos < ch.length) { this.acc.push(ch[Math.floor(this.pos)]); this.pos += this.ratio; }
    this.pos -= ch.length;
    if (this.acc.length >= 512) {
      const frame = new Int16Array(this.acc.length);
      for (let i = 0; i < this.acc.length; i++) frame[i] = Math.max(-1, Math.min(1, this.acc[i])) * 32767;
      this.port.postMessage({ pcm: frame.buffer, level: Math.sqrt(sum / ch.length) }, [frame.buffer]);
      this.acc = [];
    }
    return true;
  }
}
registerProcessor("founderos-capture", Capture);
`;

export function voiceUrl(sessionId: string | null, mode: VoiceMode, location: Location = window.location): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const query = new URLSearchParams({ mode, ...(sessionId ? { session_id: sessionId } : {}) });
  return `${scheme}://${location.host}/ws/voice?${query.toString()}`;
}

export function pcm16ToFloat(buffer: ArrayBuffer): Float32Array {
  const ints = new Int16Array(buffer);
  const out = new Float32Array(ints.length);
  for (let i = 0; i < ints.length; i++) out[i] = (ints[i] ?? 0) / 32768;
  return out;
}

/**
 * B3-fix item 1: the browser's own echo cancellation and noise suppression are asked for (the loudspeaker's speech is
 * taken out of the mic before it is sent); the backend also drops words it has just said (`echo_of`).
 */
export const MIC_AUDIO: MediaTrackConstraints = {
  channelCount: 1,
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};

export class VoiceClient {
  private socket: WebSocket | null = null;
  private mic: MediaStream | null = null;
  private captureCtx: AudioContext | null = null;
  private playCtx: AudioContext | null = null;
  /** How often the sound was paused: a line queued before a pause is shown by the sound's clock (F39). */
  private pauses = 0;
  private readonly piano = new Piano((playing, reason) => this.control({ type: "music_state", playing, reason })); // F16
  /** B4-fix2 F16: the voice server has said "music" and not "stop": it plays whenever nothing else is heard. */
  private musicWanted = false;
  private unfollowMusic: (() => void) | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private nextTime = 0;
  /** §11.4: lines waiting for their audio to be heard. */
  private timers = new Set<number>();
  private holding = false;
  private lastTranscript = "";
  /** Founder F27 (M): a muted mic sends nothing, in either mode. */
  muted = false;
  mode: VoiceMode = "ptt";

  constructor(private readonly on: VoiceHandlers) {}

  async start(sessionId: string | null, mode: VoiceMode): Promise<void> {
    this.mode = mode;
    this.on.onState("connecting");
    try {
      this.mic = await navigator.mediaDevices.getUserMedia({ audio: MIC_AUDIO });
    } catch {
      this.stopped = true;
      this.pending = [];
      this.fail("Microphone not available: allow it in the browser and try again.");
      return;
    }
    if (this.abandoned()) return; // F58: Voice off pressed while the mic was asked for: no socket, no voice
    this.captureCtx = new AudioContext();
    const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
    await this.captureCtx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);
    if (this.abandoned()) return;
    const node = new AudioWorkletNode(this.captureCtx, "founderos-capture");
    node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; level: number }>) => {
      this.on.onLevel(e.data.level);
      const open = this.socket?.readyState === WebSocket.OPEN;
      if (open && !this.muted && (this.mode === "duplex" || this.holding)) this.socket?.send(e.data.pcm);
    };
    this.captureCtx.createMediaStreamSource(this.mic).connect(node);
    this.playCtx = new AudioContext({ sampleRate: OUT_RATE });
    const socket = new WebSocket(voiceUrl(sessionId, mode));
    socket.binaryType = "arraybuffer";
    socket.onmessage = (e: MessageEvent<ArrayBuffer | string>) => {
      if (typeof e.data === "string") this.message(JSON.parse(e.data) as Record<string, unknown>);
      else this.play(e.data);
    };
    socket.onerror = () => this.fail("Voice connection failed: is the backend running?");
    socket.onclose = () => this.on.onState("off");
    this.socket = socket;
  }

  /** F58: Voice off always silences her, even pressed while the voice was still starting. */
  private abandoned(): boolean {
    if (!this.stopped) return false;
    this.mic?.getTracks().forEach((t) => t.stop());
    void this.captureCtx?.close();
    this.mic = null;
    this.captureCtx = null;
    return true;
  }

  stop(): void {
    this.stopped = true;
    this.pending = [];
    this.untap?.();
    this.wantMusic(false, "voice was turned off");
    this.flush();
    this.socket?.close();
    this.mic?.getTracks().forEach((t) => t.stop());
    void this.captureCtx?.close();
    void this.playCtx?.close();
    this.socket = null;
    this.mic = null;
    this.captureCtx = null;
    this.playCtx = null;
    this.on.onState("off");
  }

  setMode(mode: VoiceMode): void {
    this.mode = mode;
    this.control({ type: "mode", mode });
  }

  pttStart(): void {
    this.holding = true;
    this.wantMusic(false, "you pressed to speak");
    this.flush(); // the founder pressed to speak: stop talking over them at once
    this.control({ type: "ptt_start" });
  }

  pttEnd(): void {
    if (!this.holding) return;
    this.holding = false;
    this.control({ type: "ptt_end" });
    this.playMusic();
  }

  /**
   * Founder F27: stop speaking now (the Stop button under the face, or Esc). Only the speech stops: the backend drops
   * its queued lines and the audio being made; the team, its research and its numbers carry on.
   */
  hush(): void {
    this.wantMusic(false, "you stopped the sound");
    this.flush();
    this.control({ type: "hush" });
  }

  /** M7g-1: skip the line being said (the small stop under a face, or Esc). The rest is still said. */
  skip(): void {
    this.flush();
    this.control({ type: "skip" });
    this.playMusic();
  }

  /** M7g-1: ✋ Join in. The speaker pauses politely, the mic opens, and it carries on after the member is answered. */
  joinIn(): void {
    this.flush();
    this.control({ type: "join_in" });
  }

  /** §11.35 (F110): ✋ Raise hand. The speaker finishes the line, then the Advisor gives the owner the floor. */
  raiseHand(): void {
    this.control({ type: "raise_hand" });
  }

  skipIntro(): void {
    this.control({ type: "skip_intro" });
  }

  meetTeam(): void {
    this.control({ type: "meet_team" });
  }

  /** M7g-2b (F47): after Skip intro, the advisors not introduced yet. */
  continueIntros(): void {
    this.control({ type: "continue_intros" });
  }

  /** MEETING_SPEC §2: Quick (~5 min of talk) or Thorough (~15 min, with the pre-mortem). */
  setDepth(depth: "quick" | "thorough"): void {
    this.control({ type: "depth", depth });
  }

  /** B3-fix5 C2: Home's thread card opens the thread by its id; its title never goes through intent routing. */
  openThread(id: string): void {
    this.control({ type: "open_thread", id });
  }

  /** Words typed or pressed as a turn (the Close meeting button), answered aloud like speech. */
  sendText(text: string): void {
    this.control({ type: "text", text });
  }

  /** M7g-1: the Advisor's opening, once per conversation, with the member's local time of day. */
  greet(hour: number = new Date().getHours(), place: "home" | "boardroom" = "home"): void {
    this.control(() => {
      // B4b (A9): asked when it is sent: a tab opened with voice on has no sound before the first tap or key
      const sound = this.playCtx?.state !== "suspended";
      this.opening = sound;
      if (!sound && place === "home") this.greetOnTap(hour);
      return { type: "greet", hour, place, sound };
    });
  }

  /** B4b (A9): the first tap or key allows sound; her opening is asked for again then, if the owner is still on Home. */
  private greetOnTap(hour: number): void {
    const ctx = this.playCtx;
    if (!ctx || this.untap) return;
    const tapped = (): void => {
      void ctx.resume().then(() => {
        if (this.stopped || !this.untap || ctx.state === "suspended") return;
        this.untap();
        if (onHomeNow()) this.greet(hour, "home");
      });
    };
    window.addEventListener("click", tapped);
    window.addEventListener("keyup", tapped);
    this.untap = () => {
      window.removeEventListener("click", tapped);
      window.removeEventListener("keyup", tapped);
      this.untap = null;
    };
  }

  /** MEETING_SPEC §11.19: the owner left the boardroom (during "memo or keep open?" the meeting is kept open). */
  leftBoardroom(): void {
    this.control({ type: "left_boardroom" });
  }

  /** M7g-2a (brief item 3): a face tapped: only that agent comes ("advisor": back to the Advisor). */
  talkTo(agent: string): void {
    this.control({ type: "talk_to", agent });
  }

  /** B1e item 3: Mute only turns off the founder's mic. The backend drops the half-heard utterance and plays on, so
   * the team is never silenced by it; a voice suspended for that utterance plays again here too. */
  setMuted(muted: boolean): void {
    this.muted = muted;
    if (muted && this.holding) this.pttEnd();
    this.control({ type: "mute", muted });
    if (muted && this.playCtx?.state === "suspended") void this.playCtx.resume();
  }

  setQuiet(quiet: boolean): void {
    if (quiet) this.flush();
    this.control({ type: "quiet", quiet });
  }

  /** Sent while the socket is still opening (M7g-1: Join in, Meet the team or the greeting right after voice on). */
  private pending: (() => string)[] = [];
  private opening = false; // her opening was asked for with sound on: the first sound played is reported
  private untap: (() => void) | null = null; // stops waiting for the first tap
  private ready = false;
  private stopped = false;

  private control(message: Record<string, unknown> | (() => Record<string, unknown>)): void {
    const text = (): string => JSON.stringify(typeof message === "function" ? message() : message);
    if (this.ready && this.socket?.readyState === WebSocket.OPEN) this.socket.send(text());
    // F51: while the mic permission is asked there is no socket yet; the greeting (or Join in) waits for "ready"
    // instead of being dropped, and goes out in order. Nothing is kept once the client has stopped.
    else if (!this.stopped && (!this.socket || this.socket.readyState <= WebSocket.OPEN)) this.pending.push(text);
  }

  private fail(message: string): void {
    this.on.onError(message);
    this.on.onState("error");
  }

  private message(m: Record<string, unknown>): void {
    switch (m.type) {
      case "ready":
        this.ready = true;
        this.on.onReady(String(m.session_id), (m.status as Record<string, unknown>) ?? {});
        for (const text of this.pending.splice(0)) this.socket?.send(text());
        break;
      case "state":
        this.on.onState(m.state as VoiceState);
        break;
      case "partial":
        this.on.onPartial(String(m.text ?? ""));
        break;
      case "transcript":
        this.lastTranscript = String(m.text ?? "");
        this.on.onTranscript(this.lastTranscript);
        break;
      case "missed":
        this.on.onMissed();
        break;
      case "opening":
        this.on.onOpening?.(String(m.text ?? ""));
        break;
      case "unsure":
        this.on.onUnsure(String(m.text ?? ""));
        break;
      case "turn":
        // `text` is the turn as it was acted on: after "Did you say ...?" and a "yes", the words confirmed.
        this.on.onTurn(typeof m.text === "string" ? m.text : this.lastTranscript, m.outcome as TurnOutcome);
        break;
      case "say": {
        const line: VoiceLine = {
          lane: String(m.lane),
          text: String(m.text),
          speaker: typeof m.speaker === "string" ? m.speaker : "advisor",
          name: typeof m.name === "string" ? m.name : "Advisor",
          intro: m.intro === true,
          about: typeof m.about === "string" ? m.about : null,
          hand: typeof m.hand === "string" ? m.hand : null,
          gives: typeof m.gives === "string" ? m.gives : null,
          card: presenterCard(m.card),
          seats: Array.isArray(m.seats) ? m.seats.map(String) : null,
          shown: typeof m.shown === "string" ? m.shown : undefined,
        };
        // §11.4: the face lights up (and the caption changes) when the line is heard, not when it arrives: its audio
        // plays after what is already queued. Cut speech (an interrupt) cancels lines not yet heard.
        const fallback = typeof m.starts_in_ms === "number" ? m.starts_in_ms : 0;
        const wait = heardIn(this.nextTime, this.playCtx?.currentTime ?? 0, this.playCtx ? 0 : fallback);
        // §11.25: no agent ever speaks on Home (belt and braces: the backend sends `go_to` first).
        if (line.intro || line.speaker !== "advisor") toBoardroom();
        const show = () => this.on.onSay(line.lane, line.text, line);
        if (wait < 30) show();
        else {
          // B4-fix4 F39: by the clock of the sound itself: while the sound is paused (the owner spoke), that clock stands
          // still, so the next speaker's face never lights up over the line that is still to be finished.
          const due = this.nextTime;
          const pauses = this.pauses;
          const later = (ms: number) => {
            const timer = window.setTimeout(() => {
              this.timers.delete(timer);
              const left = this.playCtx && due > 0 && this.pauses !== pauses ? heardIn(due, this.playCtx.currentTime, 0) : 0;
              if (left < 30) show();
              else later(Math.max(left, 50));
            }, ms);
            this.timers.add(timer);
          };
          later(wait);
        }
        break;
      }
      case "go_to":
        // §11.25 (F98): the team is met in the boardroom: the app moves there before any introduction or agent line.
        if (m.place === "boardroom") toBoardroom();
        break;
      case "kept":
        this.on.onKept?.({ runId: String(m.run_id ?? ""), objective: String(m.objective ?? "") });
        break;
      case "join_in":
        this.on.onJoinIn?.();
        break;
      case "hand":
        this.on.onHand?.(m.up === true);
        break;
      case "seat":
        if (typeof m.agent === "string") this.on.onSeat?.(m.agent, typeof m.status === "string" ? m.status : null);
        break;
      case "hands":
        this.on.onHands?.(Array.isArray(m.hands) ? m.hands.map(String) : []);
        break;
      case "meeting":
        if (m.charter && typeof m.charter === "object") {
          if (typeof m.selected === "string") this.on.onMeeting?.(m.charter as Charter, m.selected);
          else this.on.onMeeting?.(m.charter as Charter);
        }
        break;
      case "hushed":
        this.on.onHushed?.(String(m.text ?? ""));
        break;
      case "meet":
        this.on.onMeet?.(Array.isArray(m.team) ? m.team.map(String) : []);
        break;
      case "intro_skipped":
        this.on.onIntroSkipped?.(Array.isArray(m.left) ? m.left.map(String) : []);
        break;
      case "music":
        this.wantMusic(m.on === true, String(m.reason ?? ""));
        break;
      case "vad":
        if (m.speech === true) this.piano.stop("you started to speak");
        break;
      case "pause":
        this.piano.stop("you started to speak");
        this.pauses += 1;
        void this.playCtx?.suspend();
        break;
      case "resume":
        void this.playCtx?.resume();
        break;
      case "interrupt": {
        const flushMs = this.flush();
        this.control({ type: "playback_stopped", flush_ms: flushMs });
        break;
      }
      case "metrics":
        if (m.turn) this.on.onTurnMetric(m.turn as VoiceTurnMetric);
        if (m.barge_in) this.on.onBargeIn(m.barge_in as VoiceBargeIn);
        break;
      case "error":
        this.on.onError(String(m.message ?? "voice error"));
        break;
      default:
        break;
    }
  }

  private play(buffer: ArrayBuffer): void {
    const ctx = this.playCtx;
    if (!ctx || this.stopped) return; // F58: nothing is played once Voice off was pressed
    const samples = pcm16ToFloat(buffer);
    if (samples.length === 0) return;
    const audio = ctx.createBuffer(1, samples.length, OUT_RATE);
    audio.copyToChannel(samples, 0);
    const source = ctx.createBufferSource();
    source.buffer = audio;
    source.connect(ctx.destination);
    const at = Math.max(ctx.currentTime + 0.02, this.nextTime);
    source.start(at);
    this.nextTime = at + audio.duration;
    if (this.opening && ctx.state !== "suspended") {
      this.opening = false;
      this.control({ type: "opening_played" }); // B4b (A9): only now has she greeted
    }
    this.sources.add(source);
    this.piano.stop("someone speaks");
    meetingSpeaks(() => this.hush()); // F48: one voice in the app; a sample playing stops, and a new one hushes this
    source.onended = () => {
      this.sources.delete(source);
      if (this.sources.size === 0) {
        meetingQuiet();
        this.playMusic();
      }
    };
  }

  /** B4-fix2 F16: a start that came while her last word was still heard, or a sample played, used to be lost for the
   * whole wait. It is remembered until the server says stop. */
  private wantMusic(on: boolean, reason = ""): void {
    this.musicWanted = on;
    this.unfollowMusic?.();
    this.unfollowMusic = on ? onPlaying((key) => key === null && this.playMusic()) : null;
    if (on) this.playMusic();
    else this.piano.stop(reason || undefined);
  }

  private playMusic(): void {
    const ctx = this.playCtx;
    if (!this.musicWanted || !ctx || this.stopped || this.holding || this.sources.size > 0 || this.piano.playing) return;
    if (playingKey() !== null) return; // a sample plays: after it
    if (ctx.state === "suspended") void ctx.resume();
    void this.piano.start(ctx);
  }

  /** Silence now. Returns how long it took, in ms (reported to the backend as the client's flush time). */
  private flush(): number {
    const started = performance.now();
    this.piano.stop("her speech was stopped");
    this.timers.forEach((t) => window.clearTimeout(t));
    this.timers.clear();
    this.sources.forEach((s) => {
      try {
        s.stop();
      } catch {
        // already stopped
      }
    });
    this.sources.clear();
    this.nextTime = 0;
    meetingQuiet();
    if (this.playCtx?.state === "suspended") void this.playCtx.resume();
    return Math.round((performance.now() - started) * 10) / 10;
  }
}

export const ms = (value: number | null | undefined): string => (value == null ? "–" : `${Math.round(value)} ms`);

/** The latency overlay (PRD F5): the last turn and the last barge-in, as the backend measured them. */
export function latencyLine(turn: VoiceTurnMetric | null, barge: VoiceBargeIn | null): string {
  const parts: string[] = [];
  if (turn) {
    parts.push(`first words ${ms(turn.first_audio_ms)}`, `answer ${ms(turn.first_answer_audio_ms)}`, `STT ${ms(turn.stt_ms)}`);
  }
  if (barge) parts.push(`barge-in stop ${ms(barge.stopped_ms)}${barge.verdict === "backchannel" ? " (backchannel)" : ""}`);
  return parts.join(" · ");
}
