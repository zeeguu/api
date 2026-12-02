"""The clips of a script made ready to join (clip_joining)."""

from pydub import AudioSegment
from pydub.generators import Sine

from zeeguu.core.audio_lessons.clip_joining import ONSET_KEPT, SILENCE_KEPT, WORD_GAP, SaidLine, ready_to_join
from zeeguu.core.audio_lessons.lesson_script.spoken_line import SpokenLine
from zeeguu.core.audio_lessons.lesson_script.voices import SILENCE

PADDING = 300  # ms of silence around the speech, as the TTS service returns it


def _clip(dbfs, speech=500):
    """Speech at dbfs, with PADDING ms of silence on each side."""
    silence = AudioSegment.silent(duration=PADDING)
    tone = Sine(440).to_audio_segment(duration=speech)
    return silence + tone.apply_gain(dbfs - tone.dBFS) + silence


def _said(voice, text, clip, pause):
    """A line of a script and its clip; a silence line: no voice, text or clip."""
    return SaidLine(SpokenLine(voice or SILENCE, text or "", pause), clip)


def _loudness(line):
    return round(line.clip[PADDING:-PADDING].dBFS)


def _lengths(lines):
    return [len(line.clip) for line in lines if line.clip is not None]


END_CUT = PADDING - SILENCE_KEPT  # how much a cut takes off the end
START_CUT = PADDING - ONSET_KEPT  # and off the start


# Loudness


def test_every_voice_is_as_loud_as_the_teacher():
    # A long English sentence and a short Danish word: the silence around the
    # word does not make it count as quiet
    lines = [
        _said("teacher", "Say", _clip(-24, speech=2000), 1),
        _said("teacherl2", "kaffe", _clip(-14, speech=300), 1),
        _said("woman", "Hej", _clip(-18), 1),
    ]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-24, -24, -24]


def test_a_script_without_a_teacher_keeps_its_levels():
    lines = [_said("man", "Hej", _clip(-24), 1), _said("woman", "Hej", _clip(-14), 1)]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-24, -14]


def test_a_quiet_voice_is_not_turned_up_until_it_distorts():
    # Quiet overall, but with one loud moment: turning it up to the Teacher's
    # loudness would push that moment past full scale
    loud_moment = Sine(440).to_audio_segment(duration=20).apply_gain(-1)
    quiet = Sine(440).to_audio_segment(duration=800).apply_gain(-40)
    lines = [
        _said("teacher", "Say", _clip(-6), 1),
        _said("man", "Hej", AudioSegment.silent(duration=PADDING) + loud_moment + quiet, 1),
    ]

    assert ready_to_join(lines)[1].clip.max_dBFS <= -0.9


# Silence


def test_the_pieces_of_a_teacher_sentence_lose_the_silence_between_them():
    # "The word for coffee is <l2>kaffe</l2> in Danish.": no pause between the pieces
    lines = [
        _said("teacher", "The word for coffee is", _clip(-20), 0),
        _said("teacherl2", "kaffe", _clip(-20), 0),
        _said("teacher", "in Danish.", _clip(-20), 1),
    ]

    out = ready_to_join(lines)

    assert _lengths(out) == [
        1100 - END_CUT,  # its end
        1100 - START_CUT - END_CUT,  # both ends
        1100 - START_CUT,  # its start
    ]
    # A gap as between two words where they meet; the pause after the sentence stays
    assert [line.spoken.pause for line in out] == [WORD_GAP, WORD_GAP, 1]


def test_a_piece_that_ends_a_sentence_keeps_its_pause():
    # "The word is <l2>kaffe</l2>. Say it.": the silence after "kaffe." is its full stop
    lines = [
        _said("teacher", "The word is", _clip(-20), 0),
        _said("teacherl2", "kaffe.", _clip(-20), 0),
        _said("teacher", "Say it.", _clip(-20), 1),
    ]

    assert _lengths(ready_to_join(lines)) == [1100 - END_CUT, 1100 - START_CUT, 1100]


def test_two_speakers_never_run_together():
    lines = [_said("man", "Hej!", _clip(-20), 0), _said("woman", "Hej!", _clip(-20), 1)]

    assert _lengths(ready_to_join(lines)) == [1100, 1100]


def test_lines_with_a_pause_between_them_keep_their_silence():
    lines = [
        _said("teacher", "Listen.", _clip(-20), 1),
        _said(None, None, None, 2),
        _said("woman", "Hej", _clip(-20), 1),
    ]

    out = ready_to_join(lines)

    assert _lengths(out) == [1100, 1100]
    assert [line.spoken.pause for line in out] == [1, 2, 1]


def test_a_voice_already_as_loud_as_the_teacher_is_left_alone_near_the_ceiling():
    # A tone at -3.5 dBFS on average peaks at about -0.5: closer to full scale
    # than the headroom, but it needs no change at all
    near_ceiling = _clip(-3.5)
    lines = [_said("teacher", "Say", _clip(-3.5), 1), _said("man", "Hej", near_ceiling, 1)]

    assert ready_to_join(lines)[1].clip.max_dBFS == near_ceiling.max_dBFS


def test_the_teachers_clips_stay_as_they_are():
    lines = [_said("teacher", "The word for coffee is", _clip(-22), 1), _said("teacher", "in Danish.", _clip(-26), 1)]

    assert [_loudness(line) for line in ready_to_join(lines)] == [-22, -26]


def test_a_quoted_sentence_end_keeps_its_pause():
    lines = [
        _said("teacher", 'He said "stop."', _clip(-20), 0),
        _said("teacherl2", "stop", _clip(-20), 1),
    ]

    assert _lengths(ready_to_join(lines)) == [1100, 1100]


def test_breath_before_a_word_is_cut_like_silence():
    # As Google's Danish "var med," came: 650 ms of noise at about -48 dB,
    # above what counts as silence, before the word at -10
    noise = Sine(90).to_audio_segment(duration=650).apply_gain(-48 - Sine(90).to_audio_segment(duration=650).dBFS)
    word = Sine(440).to_audio_segment(duration=500).apply_gain(-10 - Sine(440).to_audio_segment(duration=500).dBFS)
    lines = [
        _said("teacher", "The most common way to say this is", _clip(-20), 0),
        _said("teacherl2", "var med,", noise + word, 0),
        _said("teacher", "and you can also say", _clip(-20), 1),
    ]

    danish = ready_to_join(lines)[1].clip

    assert len(danish) == ONSET_KEPT + 500


def test_a_piece_that_runs_into_a_word_is_asked_for_with_a_pause_after_it(monkeypatch):
    # Sent bare, Google sometimes cut the piece's last word off ("...say this is")
    from zeeguu.core.audio_lessons import voice_synthesizer

    asked = []

    def synthesize_segment(self, text, voice_type, *args, variety, mid_sentence=False):
        asked.append((text, mid_sentence))
        return "clip.mp3"

    monkeypatch.setattr(voice_synthesizer.VoiceSynthesizer, "synthesize_segment", synthesize_segment)
    monkeypatch.setattr(voice_synthesizer.AudioSegment, "from_mp3", staticmethod(lambda path: _clip(-20)))
    synthesizer = object.__new__(voice_synthesizer.VoiceSynthesizer)
    script = (
        "Teacher: The most common way to say this is [0 seconds]\n"
        "TeacherL2: var med, [0 seconds]\n"
        "Teacher: and you can also say [0 seconds]\n"
        "TeacherL2: deltog. [1 seconds]\n"
        "Man: Vi var med. [1 seconds]\n"
    )

    synthesizer.say_script(script, "da", "en", variety=None)

    assert asked == [
        ("The most common way to say this is", True),
        ("var med,", True),
        ("and you can also say", True),
        ("deltog.", False),  # ends the sentence: its own pause
        ("Vi var med.", False),
    ]
