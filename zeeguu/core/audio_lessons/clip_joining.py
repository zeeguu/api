"""
The clips of a script made ready to join into a lesson's audio.

Each line of a script is voiced as its own clip by the TTS service, and the
clips are then joined. Two things in them sound wrong when joined as they
come (heard in the first v8 word lesson, 1 Dec 2026):

1. The voices are not equally loud: the Danish voice was louder than the
   English Teacher. So every clip is brought to the Teacher's loudness.

2. Every clip has silence at its start and end. Between two lines that is
   fine: it adds to the pause after a line. But a Teacher sentence with a
   learned-language word in it is said in pieces ("The word for coffee is" +
   "kaffe" + "in Danish.", see lesson_script.spoken_line.spoken_lines), and
   there that silence is a break in the middle of the sentence. So where the
   pieces of one sentence meet, it is cut, and a short gap the length of one
   between two words is put there instead: the same at every switch, however
   much silence the TTS service happened to leave.
"""

from dataclasses import dataclass, replace
from typing import Optional

from pydub import AudioSegment
from pydub.silence import detect_leading_silence

from zeeguu.core.audio_lessons.lesson_script.spoken_line import SpokenLine
from zeeguu.core.audio_lessons.lesson_script.voices import TEACHER, TEACHERS

# Quieter than this counts as silence (dBFS)
SILENCE_THRESHOLD = -50
# Where speech starts: the first moment within this much of the clip's
# loudest (dB). A clip can start with half a second of breath or room noise
# above SILENCE_THRESHOLD: Google's Danish "var med," had ~650 ms of it at
# -45 to -55 dB before the word at -27 (1 Dec 2026), and it was the break
# heard after "...say this is".
SPEECH_BELOW_PEAK = 30
# Kept before where speech starts, so a soft first sound is not cut: the s
# of Danish "skal" starts about 100 ms before the onset found (ms)
ONSET_KEPT = 120
# How much a cut leaves after a piece's last sound, so its fading end (the
# s of "is") is not cut into (ms)
SILENCE_KEPT = 40
# The gap between the pieces of a sentence, as between two words (s). With
# the silence the clips came with (0.3 to 0.6 s) the switch was a break;
# with 40 ms kept at each side "…say this is" ran into "var med" as if cut
# (Mircea, 1 Dec 2026). Tune by ear.
WORD_GAP = 0.15
# How far below the loudest a clip can be (full scale) a clip turned up stops,
# so it does not distort (dB)
HEADROOM = 1
# What a piece ends with when it ends a sentence: the silence after it is
# then the sentence's pause, not a break
SENTENCE_END = (".", "!", "?", "…", ":", ";")
# What can close a sentence after its full stop ('He said "stop."')
CLOSING = "\"'”’»)]"


@dataclass(frozen=True)
class SaidLine:
    """A line of a script (who says what, and the pause after it) and its
    clip, as the TTS service voiced it. A silence line has no clip."""

    spoken: SpokenLine
    clip: Optional[AudioSegment]


def ready_to_join(lines):
    """The lines, their clips evened out: no silence where the pieces of a
    sentence meet, and as loud as the Teacher. Cut first: a clip turned up or
    down would have its silence measured wrong (its noise taken for speech,
    or a soft first sound for silence)."""
    lines = without_silence_inside_sentences(lines)
    return as_loud_as_the_teacher(lines)


# 1. Loudness


def as_loud_as_the_teacher(lines):
    """Every other voice's clips at the loudness of the Teacher's. The
    Teacher's stay as they are: they are what the others are matched to. A
    script with no Teacher keeps its levels."""
    target = teacher_loudness(lines)
    if target is None:
        return lines
    return [
        replace(line, clip=at_loudness(line.clip, target)) if line.clip and line.spoken.voice != TEACHER else line
        for line in lines
    ]


def teacher_loudness(lines):
    """How loud the Teacher speaks in these lines (dBFS): all the Teacher's
    speech measured as one, so a long sentence counts for more than a short
    piece; None without a Teacher."""
    speeches = [speech_in(line.clip) for line in lines if line.spoken.voice == TEACHER]
    speeches = [speech for speech in speeches if speech is not None]
    if not speeches:
        return None
    return sum(speeches[1:], speeches[0]).dBFS


def at_loudness(clip, target):
    """clip turned up or down so its speech is target loud, but never turned
    up so far that it distorts."""
    speech = speech_in(clip)
    if speech is None:
        return clip
    # dBFS: 0 is the loudest a sound can be, everything else is below it
    # (-20 is quieter than -10). speech.dBFS is how loud the speech is on
    # average, clip.max_dBFS how loud its loudest moment is.
    wanted_change = target - speech.dBFS  # + to turn it up, - to turn it down
    if wanted_change > 0:
        # Turned up past 0, the loudest moment would be cut off and crackle
        room_below_ceiling = max(0, -clip.max_dBFS - HEADROOM)
        wanted_change = min(wanted_change, room_below_ceiling)
    return clip.apply_gain(wanted_change)


def speech_in(clip):
    """The speech in clip, the silence at its start and end left out, so a
    short word, which has as much silence around it as a long sentence, is
    not measured as quiet. None for a clip that is all silence."""
    start = silence_at_start(clip)
    end = len(clip) - silence_at_end(clip)
    speech = clip[start:end]
    if len(speech) == 0 or speech.dBFS == float("-inf"):
        return None
    return speech


# 2. Silence


def without_silence_inside_sentences(lines):
    """The lines, where one runs into the next, without the silence at the
    end of the one and at the start of the other, and WORD_GAP between them."""
    out = []
    for index, line in enumerate(lines):
        before = lines[index - 1] if index > 0 else None
        after = lines[index + 1] if index + 1 < len(lines) else None
        clip, spoken = line.clip, line.spoken
        if clip is not None:
            if before is not None and runs_into(before.spoken, spoken):
                clip = cut_silence_at_start(clip)
            if after is not None and runs_into(spoken, after.spoken):
                clip = cut_silence_at_end(clip)
                spoken = replace(spoken, pause=WORD_GAP)
        out.append(SaidLine(spoken, clip))
    return out


def runs_into(line, following):
    """Whether line and following (SpokenLines) are pieces of one Teacher
    sentence: no pause between them, both said by the Teacher (in either
    language), and line does not end the sentence. Never between two
    speakers."""
    return (
        line.pause == 0
        and line.voice in TEACHERS
        and following.voice in TEACHERS
        and not line.text.rstrip().rstrip(CLOSING).endswith(SENTENCE_END)
    )


def cut_silence_at_start(clip):
    """clip from just before its speech starts: without the silence, or the
    breath and room noise, before it."""
    return clip[max(0, speech_onset(clip) - ONSET_KEPT):]


def cut_silence_at_end(clip):
    return clip[: len(clip) - max(0, silence_at_end(clip) - SILENCE_KEPT)]


def speech_onset(clip):
    """When the speech in clip starts (ms): the first moment within
    SPEECH_BELOW_PEAK of its loudest. Measured against the loudest moment,
    not the average: the breath before a word is almost as loud as the
    average, and was taken for speech (7 Danish words checked, 1 Dec 2026).
    A clip of silence only: where its silence ends, as any clip."""
    if clip.max_dBFS == float("-inf"):
        return silence_at_start(clip)
    return detect_leading_silence(clip, silence_threshold=clip.max_dBFS - SPEECH_BELOW_PEAK)


def silence_at_start(clip):
    """How long clip is silent before the speech starts (ms)."""
    return detect_leading_silence(clip, silence_threshold=SILENCE_THRESHOLD)


def silence_at_end(clip):
    """How long clip is silent after the speech ends (ms)."""
    return detect_leading_silence(clip.reverse(), silence_threshold=SILENCE_THRESHOLD)
