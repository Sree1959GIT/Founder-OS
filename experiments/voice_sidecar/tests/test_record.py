"""The recorder's stop rule, with a fake microphone."""

import sys
import types

import numpy as np
import pytest
import record
from test_measure import LevelVad

from app.voice.audio import FRAME, IN_RATE


def fake_microphone(monkeypatch, sound, rate):
    class InputStream:
        def __init__(self, *, blocksize, callback, **_):
            self.block, self.callback = blocksize, callback

        def __enter__(self):
            for i in range(0, sound.size - self.block + 1, self.block):
                self.callback(sound[i : i + self.block, None], self.block, None, None)

        def __exit__(self, *_):
            return None

    def check_input_settings(samplerate, **_):
        if samplerate != rate:
            raise ValueError("Invalid sample rate")

    fake = types.SimpleNamespace(
        InputStream=InputStream,
        check_input_settings=check_input_settings,
        query_devices=lambda *_: {"default_samplerate": float(rate)},
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake)


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_a_take_survives_a_one_second_pause_and_stops_after_two_quiet_seconds(monkeypatch, rate):
    loud, quiet = np.full(rate, 0.5, np.float32), np.zeros(rate, np.float32)
    fake_microphone(monkeypatch, np.concatenate([quiet, loud, quiet, loud, *[quiet] * 30]), rate)
    take = record.listen(LevelVad(), None)
    assert take.size % FRAME == 0
    assert take.size / IN_RATE == pytest.approx(6, abs=0.2)


def test_silence_gives_no_take(monkeypatch):
    fake_microphone(monkeypatch, np.zeros(30 * IN_RATE, np.float32), IN_RATE)
    assert record.listen(LevelVad(), None) is None
