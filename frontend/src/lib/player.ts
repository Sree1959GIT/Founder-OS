/**
 * F48 (founder re-test, 3 Dec): ONE audio player for the whole app. Only one voice is ever heard.
 *
 * - A new Play stops whatever is playing, also a sample that is still loading (its request is cancelled).
 * - The same Play again stops it.
 * - Meeting speech (the voice socket) and samples never overlap: a sample hushes the meeting, and meeting audio
 *   stops a sample.
 */

type Owner = { key: string; stop: () => void };

let current: Owner | null = null;
const listeners = new Set<(key: string | null) => void>();

function notify(): void {
  const key = current?.key ?? null;
  listeners.forEach((l) => l(key));
}

/** What is playing or loading now ("advisor", "meeting", …), or null. */
export function playingKey(): string | null {
  return current?.key ?? null;
}

/** Follow what plays (for a Play/Stop label). Returns the unsubscribe function. */
export function onPlaying(listener: (key: string | null) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Silence everything: the sample (and its pending request) or the meeting's speech. */
export function stopAll(): void {
  const owner = current;
  current = null;
  owner?.stop();
  if (owner) notify();
}

/**
 * The meeting is speaking (audio arrived on the voice socket). Any sample stops; `hush` silences the meeting when a
 * sample starts later. Called for every chunk, so it is cheap when the meeting already holds the player.
 */
export function meetingSpeaks(hush: () => void): void {
  if (current?.key === "meeting") {
    current.stop = hush;
    return;
  }
  stopAll();
  current = { key: "meeting", stop: hush };
  notify();
}

/** The meeting has gone quiet (its speech ended or was flushed): nothing to stop any more. */
export function meetingQuiet(): void {
  if (current?.key === "meeting") {
    current = null;
    notify();
  }
}

/**
 * Plays one clip under `key`. Pressing the same key while it plays or loads stops it (and returns false).
 * `load` gets an AbortSignal: a newer Play cancels the request of one still loading.
 */
export async function playClip(key: string, load: (signal: AbortSignal) => Promise<Blob>): Promise<boolean> {
  if (current?.key === key) {
    stopAll(); // the same Play again: stop
    return false;
  }
  stopAll();
  const controller = new AbortController();
  let audio: HTMLAudioElement | null = null;
  let url = "";
  const release = () => {
    if (url) URL.revokeObjectURL(url);
    url = "";
  };
  const me: Owner = {
    key,
    stop: () => {
      controller.abort();
      if (audio) {
        audio.pause();
        audio.src = "";
      }
      release();
    },
  };
  current = me;
  notify();
  let blob: Blob;
  try {
    blob = await load(controller.signal);
  } catch (err) {
    if (current === me) {
      current = null;
      notify();
    }
    if (controller.signal.aborted) return false; // a newer Play (or Stop) took over: not an error
    throw err;
  }
  if (current !== me) return false; // superseded while the reply was on its way
  url = URL.createObjectURL(blob);
  audio = new Audio(url);
  const ended = () => {
    release();
    if (current === me) {
      current = null;
      notify();
    }
  };
  audio.onended = ended;
  audio.onerror = ended;
  try {
    await audio.play();
  } catch (err) {
    ended();
    if (controller.signal.aborted) return false;
    throw err;
  }
  return true;
}
