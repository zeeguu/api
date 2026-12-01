"""The clips of a script made ready to join (clip_joining)."""

from pydub import AudioSegment
from pydub.generators import Sine

from zeeguu.core.audio_lessons.clip_joining import SILENCE_KEPT, WORD_GAP, SaidLine, ready_to_join

PADDING = 300  # ms of silence around the speech, as the TTS service returns it


def _clip(dbfs, speech=500):
    """Speech at dbfs, with PADDING ms of silence on each side."""
    silence = AudioSegment.silent(duration=PADDING)
    tone = Sine(440).to_audio_segment(duration=speech)
    return silence + tone.apply_gain(dbfs - tone.dBFS) + silence


def _loudness(line):
    return round(line.clip[PADDING:-PADDING].dBFS)


def _lengths(lines):
    return [len(line.clip) for line in lines if line.clip is not None]


CUT = PADDING - SILENCE_KEPT  # how much a cut takes off an edge


# Loudness


def test_every_voice_is_as_loud_as_the_teacher():
    # A long English sentence and a short Danish word: the silence around the
    # word does not make it count as quiet
    lines = [
        SaidLine("teacher", "Say", _clip(-24, speech=2000), 1),
        SaidLine("teacherl2", "kaffe", _clip(-14, speech=300), 1),
        SaidLine("woman", "Hej", _clip(-18), 1),
    ]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-24, -24, -24]


def test_a_script_without_a_teacher_keeps_its_levels():
    lines = [SaidLine("man", "Hej", _clip(-24), 1), SaidLine("woman", "Hej", _clip(-14), 1)]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-24, -14]


def test_a_quiet_voice_is_not_turned_up_until_it_distorts():
    # Quiet overall, but with one loud moment: turning it up to the Teacher's
    # loudness would push that moment past full scale
    loud_moment = Sine(440).to_audio_segment(duration=20).apply_gain(-1)
    quiet = Sine(440).to_audio_segment(duration=800).apply_gain(-40)
    lines = [
        SaidLine("teacher", "Say", _clip(-6), 1),
        SaidLine("man", "Hej", AudioSegment.silent(duration=PADDING) + loud_moment + quiet, 1),
    ]

    assert ready_to_join(lines)[1].clip.max_dBFS <= -0.9


# Silence


def test_the_pieces_of_a_teacher_sentence_lose_the_silence_between_them():
    # "The word for coffee is <l2>kaffe</l2> in Danish.": no pause between the pieces
    lines = [
        SaidLine("teacher", "The word for coffee is", _clip(-20), 0),
        SaidLine("teacherl2", "kaffe", _clip(-20), 0),
        SaidLine("teacher", "in Danish.", _clip(-20), 1),
    ]

    out = ready_to_join(lines)

    assert _lengths(out) == [
        1100 - CUT,  # its end
        1100 - 2 * CUT,  # both ends
        1100 - CUT,  # its start
    ]
    # A gap as between two words where they meet; the pause after the sentence stays
    assert [line.pause_after for line in out] == [WORD_GAP, WORD_GAP, 1]


def test_a_piece_that_ends_a_sentence_keeps_its_pause():
    # "The word is <l2>kaffe</l2>. Say it.": the silence after "kaffe." is its full stop
    lines = [
        SaidLine("teacher", "The word is", _clip(-20), 0),
        SaidLine("teacherl2", "kaffe.", _clip(-20), 0),
        SaidLine("teacher", "Say it.", _clip(-20), 1),
    ]

    assert _lengths(ready_to_join(lines)) == [1100 - CUT, 1100 - CUT, 1100]


def test_two_speakers_never_run_together():
    lines = [SaidLine("man", "Hej!", _clip(-20), 0), SaidLine("woman", "Hej!", _clip(-20), 1)]

    assert _lengths(ready_to_join(lines)) == [1100, 1100]


def test_lines_with_a_pause_between_them_keep_their_silence():
    lines = [
        SaidLine("teacher", "Listen.", _clip(-20), 1),
        SaidLine(None, None, None, 2),
        SaidLine("woman", "Hej", _clip(-20), 1),
    ]

    out = ready_to_join(lines)

    assert _lengths(out) == [1100, 1100]
    assert [line.pause_after for line in out] == [1, 2, 1]


def test_a_voice_already_as_loud_as_the_teacher_is_left_alone_near_the_ceiling():
    # A tone at -3.5 dBFS on average peaks at about -0.5: closer to full scale
    # than the headroom, but it needs no change at all
    near_ceiling = _clip(-3.5)
    lines = [SaidLine("teacher", "Say", _clip(-3.5), 1), SaidLine("man", "Hej", near_ceiling, 1)]

    assert ready_to_join(lines)[1].clip.max_dBFS == near_ceiling.max_dBFS


def test_the_teachers_clips_stay_as_they_are():
    lines = [SaidLine("teacher", "The word for coffee is", _clip(-22), 1), SaidLine("teacher", "in Danish.", _clip(-26), 1)]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-22, -26]


def test_a_quoted_sentence_end_keeps_its_pause():
    lines = [
        SaidLine("teacher", 'He said "stop."', _clip(-20), 0),
        SaidLine("teacherl2", "stop", _clip(-20), 1),
    ]

    assert _lengths(ready_to_join(lines)) == [1100, 1100]
