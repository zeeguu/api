"""The clips of a script evened out before joining (voice_synthesizer.evened)."""

from pydub import AudioSegment
from pydub.generators import Sine

from zeeguu.core.audio_lessons.voice_synthesizer import EDGE_KEPT, evened


def _clip(dbfs, padding=300, speech=500):
    """Speech at dbfs with padding ms of silence on each side, as TTS returns it."""
    silence = AudioSegment.silent(duration=padding)
    tone = Sine(440).to_audio_segment(duration=speech)
    return silence + tone.apply_gain(dbfs - tone.dBFS) + silence


def test_every_voice_is_as_loud_as_the_teacher():
    # A long English sentence, a short Danish word: the word's silence around
    # it does not count
    teacher, danish = _clip(-24, speech=2000), _clip(-14, speech=300)

    out = evened([("teacher", teacher, 1), ("teacherl2", danish, 1), ("woman", _clip(-18), 1)])

    assert [round(clip[300:-300].dBFS) for clip, _ in out] == [-24, -24, -24]


def test_a_script_without_a_teacher_keeps_its_levels():
    man, woman = _clip(-24), _clip(-14)

    out = evened([("man", man, 1), ("woman", woman, 1)])

    assert [round(clip[300:-300].dBFS) for clip, _ in out] == [-24, -14]


def test_the_pieces_of_a_teacher_sentence_lose_the_silence_between_them():
    # "The word for coffee is" + <l2>kaffe</l2> + "in Danish.": 0 s between the pieces
    said = [("teacher", _clip(-20), 0), ("teacherl2", _clip(-20), 0), ("teacher", _clip(-20), 1)]

    lengths = [len(clip) for clip, _ in evened(said)]

    trimmed = 300 - EDGE_KEPT
    assert lengths[0] == 1100 - trimmed  # its end
    assert lengths[1] == 1100 - 2 * trimmed  # both ends
    assert lengths[2] == 1100 - trimmed  # its start; the pause after the sentence stays


def test_lines_with_a_pause_between_them_are_not_trimmed():
    said = [("teacher", _clip(-20), 1), (None, None, 2), ("woman", _clip(-20), 1)]

    out = evened(said)

    assert [len(clip) for clip, _ in out if clip is not None] == [1100, 1100]
    assert [silence for _, silence in out] == [1, 2, 1]
