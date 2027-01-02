/**
 * B4-fix3 F31, F35: the owner's microphone choices, kept across page changes and reloads: muted or not, and hands-free
 * or hold to talk. One state for the whole app; only the owner changes it.
 */
import type { VoiceMode } from "@/lib/voice";

export const MIC_KEY = "founderos.mic.v1";
export interface MicPrefs {
  muted: boolean;
  mode: VoiceMode;
}
const FIRST: MicPrefs = { muted: false, mode: "ptt" };

export function loadMic(): MicPrefs {
  try {
    const saved = JSON.parse(window.localStorage.getItem(MIC_KEY) ?? "{}") as Partial<MicPrefs>;
    return { muted: saved.muted === true, mode: saved.mode === "duplex" ? "duplex" : FIRST.mode };
  } catch {
    return FIRST; // no storage (a private window): the choice lasts as long as the page
  }
}

export function saveMic(change: Partial<MicPrefs>): void {
  try {
    window.localStorage.setItem(MIC_KEY, JSON.stringify({ ...loadMic(), ...change }));
  } catch {
    /* nothing to keep it in */
  }
}
