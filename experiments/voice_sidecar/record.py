"""Record yourself reading 12 lines into recordings/. Each take stops by itself after 2 seconds of quiet.

    python record.py            all lines not recorded yet
    python record.py --again    record all 12 again
    python record.py --list     show the microphones; then --mic NUMBER picks one
"""

from __future__ import annotations

import argparse
import json
import queue
import sys

import numpy as np
from common import RECORDINGS
from lines import PROMPTED

from app.voice.audio import FRAME, IN_RATE, resample, write_wav
from app.voice.vad import Endpointer

QUIET_MS = 2000
LIMIT_S = 25


def listen(vad, mic: int | None) -> np.ndarray | None:
    """One take at 16 kHz, or None when nothing was heard."""
    import sounddevice as sd

    rate = IN_RATE
    try:
        sd.check_input_settings(device=mic, samplerate=rate, channels=1)
    except Exception:  # a driver that only offers its own rate
        rate = int(sd.query_devices(mic, "input")["default_samplerate"])
    block = round(FRAME * rate / IN_RATE)
    heard: queue.Queue[np.ndarray] = queue.Queue()
    vad.reset()
    endpointer = Endpointer(0.5, silence_ms=QUIET_MS)
    take: list[np.ndarray] = []
    with sd.InputStream(samplerate=rate, channels=1, blocksize=block, dtype="float32", device=mic,
                        callback=lambda data, *_: heard.put(data[:, 0].copy())):  # fmt: skip
        while len(take) * FRAME < LIMIT_S * IN_RATE:
            frame = resample(heard.get(timeout=5), rate, IN_RATE)
            take.append(frame)
            event = endpointer.push(vad.probability(frame))
            if event is not None and event.kind == "end":
                return np.concatenate(take)
    return np.concatenate(take) if endpointer.in_speech else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--again", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--mic", type=int)
    args = parser.parse_args()
    try:
        import sounddevice as sd

        if args.list:
            print(sd.query_devices())
            return 0
        sd.query_devices(args.mic, "input")
    except Exception as exc:
        print(f"No microphone can be used: {exc}")
        return 1
    from app.voice.vad import SileroVAD

    vad = SileroVAD()
    RECORDINGS.mkdir(exist_ok=True)
    print("Read each line in your normal voice. Where you see ... stop and think for up to a second, then go on.")
    print("After the last word stay quiet: the take ends by itself after 2 seconds.\n")
    for n, (text, paused) in enumerate(PROMPTED, 1):
        path = RECORDINGS / f"founder{n:02d}.wav"
        note = path.with_suffix(".json")
        if path.is_file() and note.is_file() and not args.again:
            print(f"{n:2d}. already recorded")
            continue
        while True:
            answer = input(f"{n:2d}. {text}\n    Enter to start, s to skip, q to stop: ").strip().lower()
            if answer in ("s", "q"):
                break
            print("    Listening ...", flush=True)
            try:
                audio = listen(vad, args.mic)
            except Exception as exc:
                print(f"    The microphone failed: {exc}. Try --list and --mic.")
                return 1
            if audio is None:
                print("    Nothing was heard. Check the microphone and try again.")
                continue
            if input(f"    {audio.size / IN_RATE:.1f} s recorded. Enter to keep it, r to read it again: ").strip():
                continue
            write_wav(path, audio, IN_RATE)
            said = {"text": text.replace(" ... ", " "), "paused": paused}
            note.write_text(json.dumps(said, ensure_ascii=False), encoding="utf-8")
            break
        if answer == "q":
            break
    print(f"\nSaved in {RECORDINGS}. They stay on this PC (git ignores the folder).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
