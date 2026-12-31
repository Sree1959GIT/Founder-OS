import numpy as np
import pytest
from logic import (
    SemanticEndpointer,
    TurnEnd,
    domain_items,
    eot_passes,
    judge_turn,
    longest_pause_ms,
    missed_items,
    percentile,
    speech_bounds,
    stt_passes,
    word_errors,
    words,
)

from app.voice.audio import FRAME_MS
from app.voice.vad import Endpointer

S, Q = 0.9, 0.1  # a speech frame, a quiet frame


def ends(policy, probabilities):
    return [(i, e.frame_index) for i, p in enumerate(probabilities) if (e := policy.push(p)) and e.kind == "end"]


# --- end of turn
def test_a_finished_sentence_ends_at_the_check_and_not_at_the_ceiling():
    clip = [S] * 10 + [Q] * 60
    assert ends(SemanticEndpointer(lambda: True, 200, 1200), clip) == [(15, 9)]  # 6 quiet frames, 192 ms
    assert ends(Endpointer(silence_ms=1200), clip) == [(9 + round(1200 / FRAME_MS), 9)]


def test_an_unfinished_sentence_waits_for_the_ceiling_and_is_asked_once():
    asked = []
    policy = SemanticEndpointer(lambda: bool(asked.append(1)), 200, 1200)
    clip = [S] * 10 + [Q] * 60
    assert ends(policy, clip) == ends(Endpointer(silence_ms=1200), clip)
    assert len(asked) == 1


def test_a_pause_is_asked_about_again_after_more_speech():
    answers = iter([False, True])
    clip = [S] * 10 + [Q] * 20 + [S] * 10 + [Q] * 60
    assert ends(SemanticEndpointer(lambda: next(answers), 200, 1200), clip) == [(45, 39)]


def test_a_wrong_finished_cuts_off_and_the_rest_is_a_new_turn():
    clip = [S] * 10 + [Q] * 20 + [S] * 10 + [Q] * 60
    assert [i for i, _ in ends(SemanticEndpointer(lambda: True, 200, 1200), clip)] == [15, 45]


def test_quiet_before_any_speech_asks_nothing():
    policy = SemanticEndpointer(lambda: pytest.fail("asked"), 200, 1200)
    assert ends(policy, [Q] * 100) == []


def test_without_a_yes_it_is_exactly_the_apps_endpointer():
    probabilities = np.random.default_rng(3).random(5000) ** 3
    for ceiling in (128, 400):
        semantic = SemanticEndpointer(lambda: False, 64, ceiling)
        assert ends(semantic, probabilities) == ends(Endpointer(silence_ms=ceiling), probabilities)


def test_speech_bounds_ignore_a_lone_blip():
    clip = [Q] * 5 + [S] * 10 + [Q, Q] + [S] * 4 + [Q] * 20 + [S] + [Q] * 5
    assert speech_bounds(clip) == (5, 20)
    assert speech_bounds([Q, S, S, Q]) is None
    assert longest_pause_ms(clip, (5, 20)) == 2 * FRAME_MS


def test_judging_a_turn():
    last = 99  # speech ends at 100 frames = 3200 ms
    assert judge_turn([TurnEnd(105, 3450)], last) == {"cut_offs": 0, "wait_ms": 250}
    assert judge_turn([TurnEnd(40, 1300), TurnEnd(112, 3600)], last) == {"cut_offs": 1, "wait_ms": 400}
    assert judge_turn([], last) == {"cut_offs": 0, "wait_ms": None}


# --- words
@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Our monthly burn is about twenty five lakh rupees.", "our monthly burn is about ₹25 lakhs"),
        ("We have one point five crore in the bank.", "WE HAVE 1.5 CRORE IN THE BANK"),
        ("Raise two hundred and fifty lakh", "raise 250 lakh"),
        ("twelve thousand rupees", "₹12,000"),
        ("ten percent", "10%"),
        ("Re-run the analyst, assume three hires.", "rerun the analyst assume 3 hires"),
        ("Our MRR is up", "our m r r is up"),
        ("the Devil\u2019s Advocate", "THE DEVIL'S ADVOCATE"),
        ("a two person team", "a 2-person team"),
        ("five percent a month.", "5% a month"),
    ],
)  # fmt: skip
def test_spelling_style_is_not_an_error(one, other):
    assert words(one) == words(other)


def test_real_differences_stay():
    assert words("one two") == ["1", "2"]
    assert words("two and three") == ["2", "and", "3"]
    assert words("fifteen lakh") != words("fifty lakh")
    assert words("three hires. Two") == ["3", "hires", "2"]


def test_word_errors():
    said = ["what", "is", "our", "runway"]
    assert word_errors(said, said) == 0
    assert word_errors(said, ["what", "is", "a", "runway"]) == 1
    assert word_errors(said, ["what", "is", "runway"]) == 1
    assert word_errors(said, ["so", "what", "is", "our", "runway"]) == 1
    assert word_errors(said, []) == 4


def test_domain_words_and_figures():
    said = words("Net burn is twenty five lakh and burn matters")
    items = domain_items(said, ["burn", "Net burn", "lakh", "churn"])
    assert sorted(items) == [("25",), ("burn",), ("lakh",), ("net", "burn")]
    assert missed_items(items, words("net burn is 25 lack and burn matters")) == ["lakh"]
    assert missed_items([("burn",), ("burn",)], ["burn"]) == ["burn"]


# --- numbers and rules
def test_percentile():
    assert percentile([3, 1, 2], 50) == 2
    assert percentile([0, 100], 95) == 95
    assert percentile([None, 5], 50) == 5
    assert percentile([], 50) is None


def test_the_rules_at_their_edges():
    fixed = {"wait_p50": 1200, "cut_lines": 1}
    assert eot_passes(fixed, {"wait_p50": 800, "cut_lines": 1})
    assert not eot_passes(fixed, {"wait_p50": 801, "cut_lines": 0})
    assert not eot_passes(fixed, {"wait_p50": 200, "cut_lines": 2})
    gpu = {"final_p50": 300, "wer": 5.0}
    assert stt_passes(gpu, {"final_p50": 100, "wer": 5.0})
    assert not stt_passes(gpu, {"final_p50": 101, "wer": 1.0})
    assert not stt_passes(gpu, {"final_p50": 10, "wer": 5.1})
    assert not stt_passes(gpu, {"final_p50": None, "wer": 1.0})
