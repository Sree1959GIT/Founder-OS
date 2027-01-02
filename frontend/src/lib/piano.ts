/**
 * B4-fix1 F16 (founder decision, 27 Dec): the quiet piano while the team works. The backend says when it starts; it
 * stops at once here as well, without waiting for the backend, when anyone is heard or the owner presses to speak.
 * The loop is made in code (public/audio/README.md).
 */
import { onPlaying } from "@/lib/player";

export const PIANO_URL = "/audio/piano-loop.wav";
/** Low enough that the voice detector never takes it for speech, even with no echo cancelling (tested). */
export const PIANO_VOLUME = 0.07;
const FADE_IN_S = 1.5;

export class Piano {
  private source: AudioBufferSourceNode | null = null;
  private loop: Promise<AudioBuffer> | null = null;
  /** Counts starts and stops: a loop that finishes loading after a stop is never played. */
  private turn = 0;
  private unfollow: (() => void) | null = null;

  /** `report` (B4-fix2 F16): told of every real start and stop, with the reason, for the voice log. */
  constructor(private readonly report: (playing: boolean, reason: string) => void = () => undefined) {}

  /** Plays the loop until `stop`. Never throws: with no file or no audio there is simply no music. */
  async start(ctx: AudioContext): Promise<void> {
    this.stop("started again");
    const turn = this.turn;
    this.unfollow = onPlaying((key) => key !== null && this.stop(key === "meeting" ? "someone speaks" : "a voice sample plays")); // her voice or a sample: one sound at a time
    try {
      this.loop ??= fetch(PIANO_URL).then(async (r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return ctx.decodeAudioData(await r.arrayBuffer());
      });
      const buffer = await this.loop;
      if (turn !== this.turn) return;
      const volume = ctx.createGain();
      volume.gain.setValueAtTime(0, ctx.currentTime);
      volume.gain.linearRampToValueAtTime(PIANO_VOLUME, ctx.currentTime + FADE_IN_S);
      volume.connect(ctx.destination);
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.loop = true;
      source.connect(volume);
      source.start();
      this.source = source;
      this.report(true, "");
    } catch {
      this.loop = null; // tried again next time
      this.report(false, "the music file did not load");
    }
  }

  /** Silence at once (no fade out). */
  stop(reason = "the voice server said so"): void {
    this.turn += 1;
    const played = this.source !== null;
    this.unfollow?.();
    this.unfollow = null;
    try {
      this.source?.stop();
    } catch {
      // already stopped
    }
    this.source?.disconnect();
    this.source = null;
    if (played) this.report(false, reason);
  }

  get playing(): boolean {
    return this.source !== null;
  }
}
