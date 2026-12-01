"""
SpokenLine: one line of the expanded script. And how a line with <l2> tags
in it is said: a learned-language word inside a Teacher sentence, <l2>kaffe</l2>,
said by the teacher's own voice in the learned language (TeacherL2), joined
to the rest of the sentence. "The word for coffee is <l2>kaffe</l2>." is three
segments, not three lines the model has to write. Chirp 3 HD voices take no
SSML to switch language within a sentence, so the switch is made in segments.
"""

import re
from dataclasses import dataclass

from zeeguu.core.audio_lessons.lesson_script.voices import SILENCE, TEACHER, TEACHER_L2, label

# One <l2>…</l2> span, with the punctuation right after it:
# "<l2>kaffe</l2>. Say it." is "kaffe." then "Say it.", not "kaffe" then a
# lone ".". A tag, not the «chevrons» of A0 prompts up to v5: « » are
# quotation marks in French, Russian, Danish..., so in a Teacher line in one
# of those they cannot mark the learned language; no language writes <l2>.
L2_SPAN = re.compile(r"<l2>(.+?)</l2>([.,!?;:…]*)", re.IGNORECASE)

# Pause where a Teacher sentence switches between the teacher's two
# languages, before and after an <l2> span. None: each synthesized segment
# already starts and ends with a little silence, and listened side by side
# (25 Nov 2026), the sentence without an added pause sounded better than
# with 0.3 s. Tune by ear.
PAUSE_AT_LANGUAGE_SWITCH = 0


@dataclass(frozen=True)
class SpokenLine:
    """One line of the expanded script: who says what, slowly or not, and the
    silence after it. Formatted as a script line only when the script is
    written out (str)."""

    voice: str  # one of voices.py: TEACHER, TEACHER_L2, MAN, WOMAN, or SILENCE (parse_script)
    text: str
    pause: float  # seconds of silence after it
    slow: bool = False  # said slowly, once, as a new word is
    joined: bool = False  # a segment of a Teacher sentence that goes on in the next line

    def __str__(self):
        if self.voice == SILENCE:
            # a pause on a line of its own, as parse_script read it
            return f"[{_seconds(self.pause)} seconds]"
        slow = " [slow]" if self.slow else ""
        return f"{label(self.voice)}: {self.text}{slow} [{_seconds(self.pause)} seconds]"


def _seconds(value):
    return int(value) if float(value).is_integer() else value


def spoken_lines(voice, text, pause) -> list:
    """
    The SpokenLines that say `text`, followed by `pause` seconds. A Teacher
    line with <l2> spans in it becomes segments: the text between the spans in the
    Teacher's voice, each span in the teacher's learned-language voice
    (TeacherL2), joined by PAUSE_AT_LANGUAGE_SWITCH. In any other line the
    tags are just dropped.
    """
    if voice != TEACHER or not L2_SPAN.search(text):
        return [SpokenLine(voice, without_l2_tags(text), pause)]

    segments = []
    position = 0
    for span in L2_SPAN.finditer(text):
        teacher_text = text[position:span.start()].strip()
        if teacher_text:
            segments.append((TEACHER, teacher_text))
        learned_text, punctuation = span.groups()
        segments.append((TEACHER_L2, learned_text.strip() + punctuation))
        position = span.end()
    rest = text[position:].strip()
    if rest:
        segments.append((TEACHER, rest))

    *joined, last = segments
    return [SpokenLine(v, t, PAUSE_AT_LANGUAGE_SWITCH, joined=True) for v, t in joined] + [SpokenLine(*last, pause)]


def without_teacher_l2_spans(script):
    """A script with the <l2> spans taken out of its Teacher lines, for the
    language check: they are the learned language, not the Teacher's."""
    return "\n".join(
        re.sub(r"\s*" + L2_SPAN.pattern, "", line, flags=re.IGNORECASE) if line.lstrip().startswith("Teacher:") else line
        for line in script.split("\n")
    )


def without_l2_tags(text):
    """The text with the <l2> tags around a span removed, the span and its
    punctuation kept."""
    return L2_SPAN.sub(r"\1\2", text)


def as_written(lines):
    """
    Expanded lines (SpokenLines and blank lines "") written out, with the
    segments of a Teacher sentence (spoken_lines) joined back into one line,
    their learned-language spans in <l2> tags again: the sentence as it was
    written, followed by the pause after its last segment.
    """
    out = []
    pieces = []
    for line in lines:
        if not isinstance(line, SpokenLine):
            out.append(str(line))
            continue
        if line.voice == TEACHER_L2 and (pieces or line.joined):
            # The punctuation after the span outside the tag again, as it was
            # written: the check read "<l2>après;</l2>" as a misspelling
            words, punctuation = re.match(r"(.*?)([.,!?;:…]*)$", line.text, re.DOTALL).groups()
            pieces.append(f"<l2>{words}</l2>{punctuation}")
        else:
            pieces.append(line.text)
        if line.joined:
            continue
        if len(pieces) == 1:
            out.append(str(line))
        else:
            out.append(str(SpokenLine(TEACHER, " ".join(pieces), line.pause)))
        pieces = []
    return "\n".join(out).strip() + "\n"
