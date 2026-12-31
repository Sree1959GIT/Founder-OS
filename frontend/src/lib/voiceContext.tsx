/* eslint-disable react-refresh/only-export-components -- the hook and its provider belong together */
/**
 * Founder F9: voice (the Advisor's mic, its speech and its context) lives above the pages. The voice client is owned
 * here, at the app root, so going to Activity, Decisions or Settings never starts, stops or resets it. Pages only show
 * controls for it (`VoiceControls`, the Boardroom's caption bar, the dock on other pages).
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { VoiceClient, type Charter, type PresenterCard, type VoiceBargeIn, type VoiceLine, type VoiceMode, type VoiceState, type VoiceTurnMetric } from "@/lib/voice";
import { leftBoardroom, type TurnOutcome } from "@/lib/api";
import { loadMic, saveMic } from "@/lib/micPrefs";
import { memberOf } from "@/components/boardroom/faces";
import { onHomeNow } from "@/hooks/useRoute";
import { seatsIn, useWorkspace } from "@/lib/workspace";

export const STATE_WORDS: Record<VoiceState, string> = {
  off: "Voice off",
  connecting: "Connecting",
  idle: "Hold the mic to talk",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  interrupted: "Interrupted",
  error: "Voice unavailable",
};

export interface VoiceApi {
  voice: VoiceState;
  mode: VoiceMode;
  on: boolean;
  level: number;
  heard: string;
  /** §11.28 (F101): the last turn as the recogniser heard it (stays after it was sent, so it can be corrected). */
  lastHeard: string;
  /** What the Advisor is saying now (for the live caption). */
  saying: string;
  missed: boolean;
  unsure: string;
  error: string | null;
  turn: VoiceTurnMetric | null;
  barge: VoiceBargeIn | null;
  connect: () => Promise<void>;
  disconnect: () => void;
  pttStart: () => void;
  pttEnd: () => void;
  switchMode: (mode: VoiceMode) => void;
  /** Founder F27: who the member is talking to (a face they tapped), or null. */
  talkingTo: { id: string; name: string } | null;
  /** Tap a face: voice on if needed, hands-free, talking to that agent. The same face again stops listening. */
  talkTo: (id: string, name: string) => Promise<void>;
  /** Stop all speech now. Never stops the team. */
  hush: () => void;
  /** M7g-1: who is speaking now (agent type and name); the Advisor when nothing says otherwise. */
  speaker: { id: string; name: string };
  /** M7g-1: skip the line being said (the stop under the speaking face, or Esc). The rest is still said. */
  skip: () => void;
  /** M7g-1: ✋ Join in (also Space while someone speaks, in the Boardroom). */
  joinIn: () => Promise<void>;
  /** §11.35: ✋ Raise hand, and whether the owner's hand is up now. */
  raiseHand: () => Promise<void>;
  handUp: boolean;
  /** M7g-1: the team being introduced (in order), the faces that have joined so far, and whether it is under way. */
  introTeam: string[];
  joined: string[];
  introducing: boolean;
  skipIntro: () => void;
  meetTeam: () => Promise<void>;
  /** M7g-2b (F47): the advisors a skipped introduction did not reach ("Continue the intros"). */
  introLeft: string[];
  continueIntros: () => Promise<void>;
  /** A turn pressed as a button (Close meeting), answered aloud when voice is on. False: voice is off. */
  sendText: (text: string) => boolean;
  /** B3-fix5 C2: opens a thread by its id on the voice socket (false: no voice; the caller posts it). */
  openThread: (id: string) => boolean;
  /** The Advisor's opening (once per conversation; the backend keeps count). */
  /** The Advisor's opening, once per conversation: on Home, or "Welcome to the boardroom" (M7g-2a). */
  greet: (place?: "home" | "boardroom") => void;
  /** A short note from the voice ("Speech stopped. The team keeps working…"), or "". */
  note: string;
  /** MEETING_SPEC §2: the charter of the meeting at the table, or null. */
  charter: Charter | null;
  /** §11.5: the agents with a raised hand (✋ on their face), in order. */
  hands: string[];
  /** B2 A2: the seats of agents the owner is waiting on: agent type -> "thinking" or "slow". */
  thinking: Record<string, string>;
  /** §11.18: the card of the line being heard (shown beside its speaker's face while it speaks), or null. */
  presenting: PresenterCard | null;
  /** §11.13: a meeting kept open in this workspace, or null ("Continue the meeting"). */
  kept: { runId: string; objective: string } | null;
  continueMeeting: () => void;
  /** §11.12: the cost check-in waiting for the owner ("Shall I continue?"), or "" (the Continue button shows). */
  costAsk: string;
  continueSpend: () => void;
  /** MEETING_SPEC §2: Quick or Thorough (the Welcome toggle); sent to the backend whenever voice is on. */
  depth: "quick" | "thorough";
  setDepth: (depth: "quick" | "thorough") => void;
  muted: boolean;
  toggleMute: () => void;
  /** F31: the top bar's button with the voice off: hands-free listening, unmuted, on any page. */
  micOn: () => Promise<boolean>;
}

const Context = createContext<VoiceApi | null>(null);
/** §11.13: what the Continue the meeting button says. */
export const CONTINUE_WORDS = "Continue the meeting.";
/** §11.12: what the Continue button beside the cost line says. */
export const SPEND_WORDS = "Continue.";

/** A friendly line for a blocked microphone (the brief: HTTPS and permission are needed, on phones above all). */
export function micProblem(message: string, secure: boolean = window.isSecureContext): string {
  const aboutMic = /mic|getusermedia|mediadevices|notallowed|permission|audio input|undefined is not an object/i.test(message);
  if (!secure && aboutMic) {
    return "The microphone needs a secure (https) address. Open FounderOS on this PC, or use typing for now.";
  }
  if (/denied|notallowed|permission/i.test(message)) {
    return "The microphone is blocked. Allow it in the browser's site settings (the lock icon), then try again.";
  }
  if (/notfound|no.*(device|microphone)/i.test(message)) return "No microphone was found. Plug one in, or type instead.";
  return message;
}

/** A key pressed in a text box, a list or a button that Space would press is the member typing, not talking. */
export function typingIn(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  return ["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A", "SUMMARY"].includes(target.tagName) || target.getAttribute("role") === "separator";
}

export function VoiceProvider({ children }: { children: ReactNode }) {
  const { state, spoken, send, dispatch } = useWorkspace();
  const client = useRef<VoiceClient | null>(null);
  const [voice, setVoice] = useState<VoiceState>("off");
  const [mode, setMode] = useState<VoiceMode>(() => loadMic().mode);
  const [level, setLevel] = useState(0);
  const [heard, setHeard] = useState("");
  const [lastHeard, setLastHeard] = useState("");
  const [saying, setSaying] = useState("");
  const [missed, setMissed] = useState(false);
  const [unsure, setUnsure] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [turn, setTurn] = useState<VoiceTurnMetric | null>(null);
  const [barge, setBarge] = useState<VoiceBargeIn | null>(null);
  const [talkingTo, setTalkingTo] = useState<{ id: string; name: string } | null>(null);
  const [muted, setMuted] = useState(() => loadMic().muted); // F31: one state, kept across pages and reloads
  const mutedRef = useRef(muted);
  const [speaker, setSpeaker] = useState<{ id: string; name: string }>({ id: "advisor", name: "Advisor" });
  const [introTeam, setIntroTeam] = useState<string[]>([]);
  const [joined, setJoined] = useState<string[]>([]);
  const [introducing, setIntroducing] = useState(false);
  const [introLeft, setIntroLeft] = useState<string[]>([]);
  const [note, setNote] = useState("");
  const [charter, setCharter] = useState<Charter | null>(null);
  const [hands, setHands] = useState<string[]>([]);
  const [thinking, setThinking] = useState<Record<string, string>>({});
  const [handUp, setHandUp] = useState(false);
  const [presenting, setPresenting] = useState<PresenterCard | null>(null);
  const [kept, setKept] = useState<{ runId: string; objective: string } | null>(null);
  const [costAsk, setCostAsk] = useState("");
  const charterRef = useRef(charter);
  charterRef.current = charter;
  const [depth, setDepthState] = useState<"quick" | "thorough">("quick");
  const depthRef = useRef(depth);
  depthRef.current = depth;
  const voiceRef = useRef(voice);
  voiceRef.current = voice;
  const talkingRef = useRef(talkingTo);
  talkingRef.current = talkingTo;
  const spokenRef = useRef(spoken);
  spokenRef.current = spoken;
  // §11.15, §11.19: an outcome with no words of the owner's (a face tapped, the boardroom left) still says who is
  // seated and whether the meeting was kept open.
  const seated = useCallback(
    (outcome: TurnOutcome) => {
      const seats = seatsIn(outcome as unknown as Record<string, unknown>);
      if (seats !== undefined) dispatch({ type: "seats", seats });
      if (outcome.topic) dispatch({ type: "topic", topic: outcome.topic }); // F179 (fix round 11)
      if (outcome.open_meeting !== undefined) dispatch({ type: "open-meeting", meeting: outcome.open_meeting }); // F32
      if (outcome.meeting === "kept" || outcome.meeting === "closed") dispatch({ type: "meeting", closed: true });
    },
    [dispatch],
  );
  const seatedRef = useRef(seated);
  seatedRef.current = seated;
  const seatsRef = useRef(state.seats);
  seatsRef.current = state.seats;
  const sessionRef = useRef(state.sessionId);
  sessionRef.current = state.sessionId;
  const modeRef = useRef(mode);
  modeRef.current = mode;
  // M7g-2a (brief item 8): the mic mode before Join in, put back once the member has been answered.
  const beforeJoin = useRef<VoiceMode | null>(null);
  const restoreMode = useCallback(() => {
    const before = beforeJoin.current;
    beforeJoin.current = null;
    if (before && before !== modeRef.current) {
      setMode(before);
      modeRef.current = before;
      client.current?.setMode(before);
    }
  }, []);

  /** B4-fix2 F21: the mic on or off. Unmuted always means listening hands-free: whatever was pressed while muted (her
   *  face, Space, Join in) had left the mic on "hold to talk", so every turn needed a click, on every page. */
  const mute = useCallback((next: boolean) => {
    mutedRef.current = next;
    setMuted(next);
    saveMic({ muted: next });
    client.current?.setMuted(next);
    if (next) return;
    beforeJoin.current = null;
    saveMic({ mode: "duplex" });
    if (modeRef.current !== "duplex") {
      setMode("duplex");
      modeRef.current = "duplex";
      client.current?.setMode("duplex");
    }
  }, []);

  const connect = useCallback(async () => {
    if (client.current) return; // already on: a second tap never opens a second socket
    setError(null);
    const c = new VoiceClient({
      onState: setVoice,
      onReady: () => undefined,
      onPartial: setHeard,
      onTranscript: (text) => {
        setHeard(text);
        if (text.trim()) setLastHeard(text.trim());
        if (text.trim()) setMissed(false);
      },
      onMissed: () => {
        setHeard("");
        setMissed(true);
      },
      onOpening: (text) => setSaying(text),
      onUnsure: (text) => {
        setHeard("");
        setUnsure(text);
      },
      onTurn: (text, outcome) => {
        if (text.trim()) restoreMode(); // Join in: the member has spoken
        if (outcome.talking_to) setTalkingTo(outcome.talking_to === "advisor" ? null : { id: outcome.talking_to, name: memberOf(outcome.talking_to).name });
        setHeard("");
        setMissed(false);
        setUnsure("");
        if (text.trim()) spokenRef.current(text, outcome);
        else seatedRef.current(outcome); // a face tapped, or the boardroom left: the table still follows the floor
        if (text.trim()) setCostAsk(""); // any answer ends the check-in question on screen
        if (outcome.meeting === "kept") {
          const objective = charterRef.current?.objective ?? "";
          setKept({ runId: outcome.run_id ?? "", objective });
          setHands([]);
        } else if (outcome.meeting === "closed") setHands([]);
        else if (outcome.meeting === "open") setKept(null);
      },
      onSay: (_lane, text, line?: VoiceLine) => {
        setSaying(text);
        // B3-fix item 2: the line is in the transcript as it is heard, with the name of the agent who said it
        const who = line && line.speaker !== "advisor" ? line.name : undefined;
        dispatch({ type: "said", text, who, shown: line?.shown });
        setNote("");
        if (text.startsWith("As I was saying")) restoreMode(); // Join in with nothing said: she carries on
        setSpeaker({ id: line?.speaker ?? "advisor", name: line?.name ?? "Advisor" });
        setPresenting(line?.card ?? null); // §11.18: in step with the voice; the next line replaces or clears it
        if (line?.seats) dispatch({ type: "seats", seats: line.seats }); // B1 (part 8 d): the seat comes with its line
        const raised = line?.hand;
        const given = line?.gives;
        if (raised || given) setHands((h) => [...h.filter((a) => a !== given), ...(raised && !h.includes(raised) ? [raised] : [])]);
        if ((line?.speaker ?? "advisor") === "advisor" && text.endsWith("Shall I continue?") && text.startsWith("We've used")) setCostAsk(text);
        if (line?.intro) {
          const face = line.about ?? (line.speaker !== "advisor" ? line.speaker : null);
          if (face) setJoined((j) => (j.includes(face) ? j : [...j, face]));
        } else {
          setIntroducing(false); // the introduction is over (or was cut short by an answer)
        }
      },
      onJoinIn: () => {
        setNote("");
        setHandUp(false); // the floor was given
      },
      onHand: (up) => setHandUp(up),
      onSeat: (agent, status) =>
        setThinking((t) => {
          const next = Object.fromEntries(Object.entries(t).filter(([a]) => a !== agent));
          return status ? { ...next, [agent]: status } : next;
        }),
      onHands: (list) => setHands(list),
      onMeeting: (next) => {
        setCharter(next);
        setHands([]);
      },
      onKept: (next) => setKept(next),
      onHushed: (text) => setNote(text),
      onMeet: (team) => {
        setIntroTeam(team);
        setJoined([]);
        setIntroducing(team.length > 0);
        setIntroLeft([]);
      },
      onIntroSkipped: (left) => {
        setIntroducing(false);
        setIntroLeft(left);
      },
      onTurnMetric: setTurn,
      onBargeIn: setBarge,
      onLevel: setLevel,
      onError: (message) => setError(micProblem(message)),
    });
    client.current = c;
    try {
      c.muted = mutedRef.current; // F31: muted before a reload is still muted: nothing is sent, not even a moment
      await c.start(sessionRef.current, modeRef.current);
      if (mutedRef.current) c.setMuted(true);
      c.setDepth(depthRef.current); // queued until the socket is ready (F51)
    } catch (err) {
      client.current = null;
      setError(micProblem(err instanceof Error ? err.message : String(err)));
    }
  }, [restoreMode, dispatch]);

  const disconnect = useCallback(() => {
    client.current?.stop();
    client.current = null;
    setVoice("off");
    setSaying("");
    setTalkingTo(null);
    beforeJoin.current = null;
    setSpeaker({ id: "advisor", name: "Advisor" });
    setIntroducing(false);
    setPresenting(null);
  }, []);

  useEffect(() => () => client.current?.stop(), []);
  useEffect(() => client.current?.setQuiet(state.quiet), [state.quiet]);

  // MEETING_SPEC §11.19: leaving the boardroom while she waits for "memo or keep open?" keeps the meeting open quietly.
  // The backend decides (nothing changes at any other moment); the voice socket tells it, else the REST call.
  const sessionIdRef = useRef(state.sessionId);
  sessionIdRef.current = state.sessionId;
  useEffect(() => {
    if (typeof window === "undefined") return;
    let was = window.location.hash;
    const onHash = () => {
      const now = window.location.hash;
      const left = was.startsWith("#/boardroom") && !now.startsWith("#/boardroom");
      was = now;
      if (!left) return;
      setPresenting(null);
      if (client.current) client.current.leftBoardroom();
      else if (sessionIdRef.current) {
        void leftBoardroom(sessionIdRef.current)
          .then((outcome) => {
            if (!outcome) return;
            seatedRef.current(outcome);
            if (outcome.meeting === "kept") setKept({ runId: outcome.run_id ?? "", objective: charterRef.current?.objective ?? "" });
          })
          .catch(() => undefined); // the backend is down: nothing waits on return anyway
      }
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const switchMode = useCallback((next: VoiceMode) => {
    setMode(next);
    modeRef.current = next;
    client.current?.setMode(next);
  }, []);
  const pttStart = useCallback(() => client.current?.pttStart(), []);
  const pttEnd = useCallback(() => client.current?.pttEnd(), []);
  const hush = useCallback(() => {
    client.current?.hush();
    setSaying("");
  }, []);
  const skip = useCallback(() => {
    client.current?.skip();
    setSaying("");
  }, []);
  const skipIntro = useCallback(() => {
    client.current?.skipIntro();
    setIntroducing(false);
  }, []);
  // B3-fix4 B5 (17 Dec: the Home greeting was spoken in the boardroom and on Settings): her greeting is asked for only
  // while the address is Home (a component that renders once during a move never greets)
  const greet = useCallback((place: "home" | "boardroom" = "home") => {
    if (place === "home" && !onHomeNow()) return;
    client.current?.greet(undefined, place);
  }, []);
  // F35: the mode kept over a reload is the owner's own (never the moment Space is held, or a Join in)
  const keepMode = useCallback((next: VoiceMode) => saveMic({ mode: next }), []);
  const toggleMute = useCallback(() => {
    mute(!mutedRef.current);
  }, [mute]);
  const talkTo = useCallback(
    async (id: string, name: string) => {
      // B3-fix4 B6 (17 Dec: tapping a face did not switch hands-free on or off): the same face again, while hands-free
      // is on for it, turns hands-free off. For the Advisor "talking to her" is hands-free with no agent chosen (a
      // turn of hers clears `talkingTo`, so it never decides the toggle on its own).
      const current = talkingRef.current?.id ?? (modeRef.current === "duplex" ? "advisor" : null);
      if (client.current && mutedRef.current) mute(false); // F21: a tap on a face is a wish to be heard
      else if (client.current && modeRef.current === "duplex" && current === id && !seatsRef.current?.length) {
        // F35 (31 Dec: "Listening" became "Hold to talk" during the meeting): with a meeting open a tap on a face is only
        // ever a wish to talk to that one; Mute is how the owner stops being heard.
        // Outside a meeting, the same face again: stop listening hands-free (voice stays on; Space still holds to talk).
        setTalkingTo(null);
        switchMode("ptt");
        keepMode("ptt");
        return;
      }
      const before = talkingRef.current;
      setTalkingTo({ id, name });
      // M7g-2a (brief item 3): another agent's face brings only that agent; the Advisor's face brings her back.
      const ask = id !== "advisor" || (before !== null && before.id !== "advisor");
      if (client.current) {
        switchMode("duplex");
        keepMode("duplex");
        if (ask) client.current.talkTo(id);
        return;
      }
      if (mutedRef.current) mute(false); // F21: a tap on a face is a wish to be heard
      setMode("duplex");
      modeRef.current = "duplex";
      keepMode("duplex");
      await connect();
      const opened = client.current as VoiceClient | null; // set by connect()
      if (!opened) setTalkingTo(null); // the mic or the socket failed: nobody is being talked to
      else if (ask) opened.talkTo(id);
    },
    [connect, keepMode, mute, switchMode],
  );

  /** Voice on (hands-free, not muted) if needed; true once the socket is there. */
  const ensureHandsFree = useCallback(async (): Promise<boolean> => {
    if (!client.current) {
      if (mutedRef.current) mute(false);
      setMode("duplex");
      modeRef.current = "duplex";
      keepMode("duplex");
      await connect();
      return client.current !== null;
    }
    if (mutedRef.current) mute(false);
    if (modeRef.current !== "duplex") switchMode("duplex");
    return true;
  }, [connect, keepMode, mute, switchMode]);
  const micOn = ensureHandsFree;
  const joinIn = useCallback(async () => {
    // F21: with the voice off, or the mic muted, there is no mode to go back to: it stays hands-free
    const before = client.current && !mutedRef.current ? modeRef.current : "duplex";
    if (await ensureHandsFree()) {
      if (client.current && beforeJoin.current === null) beforeJoin.current = before;
      client.current?.joinIn();
    }
  }, [ensureHandsFree]);
  const raiseHand = useCallback(async () => {
    if (await ensureHandsFree()) {
      setHandUp(true);
      client.current?.raiseHand();
    }
  }, [ensureHandsFree]);
  const meetTeam = useCallback(async () => {
    setIntroLeft([]);
    if (await ensureHandsFree()) client.current?.meetTeam();
  }, [ensureHandsFree]);
  const continueIntros = useCallback(async () => {
    setIntroLeft([]);
    if (await ensureHandsFree()) client.current?.continueIntros();
  }, [ensureHandsFree]);
  const sendText = useCallback((text: string) => {
    if (!client.current) return false;
    client.current.sendText(text);
    return true;
  }, []);
  const openThread = useCallback((id: string) => {
    if (!client.current) return false;
    client.current.openThread(id);
    return true;
  }, []);
  // §11.13 / §11.12: the buttons say what the owner would say (aloud with voice on, typed otherwise).
  const continueMeeting = useCallback(() => {
    if (!sendText(CONTINUE_WORDS)) void send(CONTINUE_WORDS);
    setKept(null);
  }, [sendText, send]);
  const continueSpend = useCallback(() => {
    if (!sendText(SPEND_WORDS)) void send(SPEND_WORDS);
    setCostAsk("");
  }, [sendText, send]);

  // Founder F27 keys, anywhere but while typing: Esc = skip the line being said, M = mute the mic. Space only in the
  // Boardroom (founder F40: on every other page it scrolls and never touches the mic): hold to talk, or, while
  // someone speaks, Join in (M7g-1).
  const held = useRef(false);
  const handsFreeBefore = useRef(false); // F21: Space held while hands-free goes back to hands-free
  useEffect(() => {
    const down = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape" && client.current) {
        skip(); // Esc skips the line being said wherever the focus is
        return;
      }
      if (typingIn(e.target)) return;
      if (e.code === "Space") {
        if (!document.querySelector("[data-voice-keys]")) return; // F40: outside the Boardroom Space scrolls
        e.preventDefault();
        if (e.repeat || held.current) return;
        if (client.current && voiceRef.current === "speaking") {
          void joinIn(); // M7g-1: Space while someone speaks is Join in
          return;
        }
        held.current = true;
        void (async () => {
          if (!client.current) await connect();
          else if (mutedRef.current) mute(false);
          if (modeRef.current !== "ptt") {
            handsFreeBefore.current = true;
            switchMode("ptt");
          }
          if (held.current) client.current?.pttStart();
        })();
      } else if ((e.key === "m" || e.key === "M") && client.current) {
        e.preventDefault();
        toggleMute();
      }
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== "Space" || !held.current) return;
      held.current = false;
      client.current?.pttEnd();
      if (handsFreeBefore.current) switchMode("duplex");
      handsFreeBefore.current = false;
    };
    // F35: Space let go in another window never reaches this page: the mode went on as "Hold to talk"
    const away = () => {
      if (held.current) up(new KeyboardEvent("keyup", { code: "Space" }));
    };
    window.addEventListener("keydown", down);
    window.addEventListener("keyup", up);
    window.addEventListener("blur", away);
    return () => {
      window.removeEventListener("keydown", down);
      window.removeEventListener("keyup", up);
      window.removeEventListener("blur", away);
    };
  }, [connect, joinIn, mute, skip, switchMode, toggleMute]);

  const setDepth = useCallback((next: "quick" | "thorough") => {
    setDepthState(next);
    depthRef.current = next;
    client.current?.setDepth(next);
  }, []);

  const value = useMemo<VoiceApi>(
    () => ({
      voice,
      mode,
      on: voice !== "off" && voice !== "error",
      level,
      heard,
      lastHeard,
      saying,
      missed,
      unsure,
      error,
      turn,
      barge,
      connect,
      disconnect,
      pttStart,
      pttEnd,
      switchMode,
      talkingTo,
      talkTo,
      hush,
      muted,
      toggleMute,
      micOn,
      speaker,
      skip,
      joinIn,
      raiseHand,
      handUp,
      introTeam,
      joined,
      introducing,
      skipIntro,
      meetTeam,
      introLeft,
      continueIntros,
      sendText,
      openThread,
      greet,
      note,
      charter,
      hands,
      thinking,
      presenting,
      kept,
      continueMeeting,
      costAsk,
      continueSpend,
      depth,
      setDepth,
    }),
    [charter, hands, thinking, presenting, kept, continueMeeting, costAsk, continueSpend, depth, setDepth, voice, mode, level, heard, lastHeard, saying, missed, unsure, error, turn, barge, connect, disconnect, pttStart, pttEnd, switchMode, talkingTo, talkTo, hush, muted, toggleMute, micOn, speaker, skip, joinIn, raiseHand, handUp, introTeam, joined, introducing, skipIntro, meetTeam, introLeft, continueIntros, sendText, openThread, greet, note],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export function useVoice(): VoiceApi {
  const value = useContext(Context);
  if (!value) throw new Error("useVoice outside VoiceProvider");
  return value;
}
