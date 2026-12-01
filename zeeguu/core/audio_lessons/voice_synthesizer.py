"""
Voice synthesizer for audio lessons using Google Cloud Text-to-Speech and Azure TTS.
Uses Azure for languages not well-supported by Google (e.g., Greek with male voices).
"""

import os
import hashlib
from dataclasses import dataclass
from typing import List, Tuple
from google.cloud import texttospeech
from pydub import AudioSegment

from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.audio_lessons.voice_config import (
    get_voice_id,
    get_teacher_voice,
    normalize_language_code,
    VOICE_CONFIG,
)
from zeeguu.core.audio_lessons.azure_voice_synthesizer import AzureVoiceSynthesizer
from zeeguu.core.audio_lessons.script_parser import parse_script, unknown_speaker_labels
from zeeguu.logging import log

# For lines marked [slow]: a new word said once slowly in an A0 lesson.
SLOW_SPEAKING_RATE = 0.7

# Quieter than this is silence, for trimming a clip's edges (dBFS)
SILENCE_THRESHOLD = -50
# Kept at a trimmed edge, so a word does not start or end clipped (ms)
EDGE_KEPT = 40
# Below full scale, where a clip turned up stops (dB)
PEAK_HEADROOM = 1
# The voices of a Teacher sentence's pieces (spoken_lines), and what ends a sentence
SENTENCE_VOICES = ("teacher", "teacherl2")
SENTENCE_END = (".", "!", "?", "…", ":", ";")


def evened(said):
    """
    The clips of a script, ready to join: [(clip, seconds of silence after)]
    from said, [(voice, text, clip, seconds of silence after)] (voice, text
    and clip None for a silence line).

    Every voice at the loudness of the script's Teacher: the voices come from
    the TTS service at different levels, and in a word lesson the Danish voice
    was louder than the English Teacher (1 Dec 2026). Measured on the speech
    only, and never turned up past the clip's peak. A script with no Teacher
    keeps its levels.

    And the pieces of one Teacher sentence (spoken_lines: the Teacher's voice,
    then a learned-language word in the other, with 0 s between them) without
    the silence the TTS service puts at the start and end of every clip,
    which made a break at each switch of language. Not where a piece ends a
    sentence ("<l2>kaffe</l2>. Say it."): that silence is its pause.
    """
    measured = [(voice, text, clip, after, _speech(clip) if clip is not None else None) for voice, text, clip, after in said]
    teacher = [m for voice, _, _, _, m in measured if voice == "teacher" and m]
    total = sum(m.length for m in teacher)
    level = sum(m.dbfs * m.length for m in teacher) / total if total else None

    out = []
    glued = False  # the clip before this one runs straight into it
    for index, (voice, text, clip, after, m) in enumerate(measured):
        if clip is not None:
            if level is not None and m:
                # never past full scale: a gain set from loudness can push peaks over it
                clip = clip.apply_gain(min(level - m.dbfs, -clip.max_dBFS - PEAK_HEADROOM))
            next_voice = measured[index + 1][0] if index + 1 < len(measured) else None
            glues = (
                after == 0
                and voice in SENTENCE_VOICES
                and next_voice in SENTENCE_VOICES
                and not text.rstrip().endswith(SENTENCE_END)
            )
            if m:
                start = max(0, m.start - EDGE_KEPT) if glued else 0
                end = min(len(clip), m.end + EDGE_KEPT) if glues else len(clip)
                clip = clip[start:end]
        else:
            glues = False
        out.append((clip, after))
        glued = glues
    return out


@dataclass(frozen=True)
class _Speech:
    start: int  # ms of silence before it
    end: int  # ms where the silence after it begins
    dbfs: float
    length: int


def _speech(clip):
    """Where the speech in clip is and how loud, its silent edges left out:
    a short word has as much silence around it as a long sentence, which
    would otherwise count as quiet. None for a clip of silence only."""
    from pydub.silence import detect_leading_silence

    start = detect_leading_silence(clip, silence_threshold=SILENCE_THRESHOLD)
    end = len(clip) - detect_leading_silence(clip.reverse(), silence_threshold=SILENCE_THRESHOLD)
    if end <= start or clip[start:end].dBFS == float("-inf"):
        return None
    return _Speech(start, end, clip[start:end].dBFS, end - start)


class VoiceSynthesizer:
    """Handles text-to-speech synthesis and audio file management."""

    def __init__(self):
        """Initialize the Google Cloud TTS client and Azure TTS client if needed."""
        self.google_client = texttospeech.TextToSpeechClient()

        # Initialize Azure client (lazy initialization on first use)
        self.azure_client = None

        self.audio_dir = ZEEGUU_DATA_FOLDER + "/audio"
        self.lessons_dir = os.path.join(self.audio_dir, "lessons")
        self.segments_dir = os.path.join(self.audio_dir, "segments")

        # Create directories if they don't exist
        os.makedirs(self.lessons_dir, exist_ok=True)
        os.makedirs(self.segments_dir, exist_ok=True)

    def _uses_azure(self, language_code: str) -> bool:
        """Check if this language uses Azure instead of Google."""
        try:
            full_code = normalize_language_code(language_code)
            config = VOICE_CONFIG.get(full_code, {})
            return config.get("provider") == "azure"
        except ValueError:
            return False

    def _get_azure_client(self) -> AzureVoiceSynthesizer:
        """Get or create the Azure TTS client (lazy initialization)."""
        if self.azure_client is None:
            self.azure_client = AzureVoiceSynthesizer()
        return self.azure_client

    def get_voice_config(self, voice_type: str, language_code: str, teacher_language: str = None, *, variety: str) -> dict:
        """Get the voice configuration for TTS.

        Args:
            voice_type: Type of voice (teacher, man, woman)
            language_code: Language code for the target language
            teacher_language: Optional language code for teacher voice (defaults to English)
            variety: ISO 3166-1 alpha-2 country of the learner's variety, or None
                for no preference. Required, and keyword-only, on every method
                down this path: None is a real answer here, so a default would
                make "the learner asked for nothing" and "this caller has never
                heard of varieties" the same call, and both come out in the
                language's default accent with nothing to catch it. Applies only
                to the voices speaking the language being LEARNED; the teacher
                speaks the learner's own language, where a variety of the target
                language means nothing.
        """
        if voice_type == "teacherl2":
            # TeacherL2: same voice identity as teacher, but speaking the target language
            normalized_language = normalize_language_code(language_code, variety)
            voice_id = get_voice_id(language_code, "teacher", variety)
            language = normalized_language
        elif voice_type == "teacher":
            # If teacher_language is specified, use that language's teacher voice
            if teacher_language:
                normalized_language = normalize_language_code(teacher_language)
                voice_id = get_voice_id(teacher_language, "teacher")
                language = normalized_language
            else:
                # Default to English teacher voice
                voice_id = get_teacher_voice()
                language = "en-US"
        else:
            # Normalize the language code and get the voice
            normalized_language = normalize_language_code(language_code, variety)
            voice_id = get_voice_id(language_code, voice_type, variety)
            language = normalized_language

        return {"language_code": language, "name": voice_id}

    def text_to_speech(
        self, text: str, voice_config: dict, speaking_rate: float = 1.0
    ) -> bytes:
        """
        Convert text to speech using Google Cloud TTS or Azure TTS.
        Routes to appropriate provider based on language configuration.
        """
        language_code = voice_config["language_code"]
        voice_name = voice_config["name"]

        # Check if we should use Azure for this language
        if self._uses_azure(language_code):
            log(f"Using Azure TTS for {language_code}")
            azure_client = self._get_azure_client()
            return azure_client.text_to_speech(
                text=text,
                voice_id=voice_name,
                speaking_rate=speaking_rate,
                language_code=language_code,
            )
        else:
            # Use Google TTS (default)
            synthesis_input = texttospeech.SynthesisInput(text=text)

            voice = texttospeech.VoiceSelectionParams(
                language_code=language_code, name=voice_name
            )

            audio_config = texttospeech.AudioConfig(
                audio_encoding=texttospeech.AudioEncoding.MP3,
                speaking_rate=speaking_rate,
            )

            response = self.google_client.synthesize_speech(
                input=synthesis_input, voice=voice, audio_config=audio_config
            )

            return response.audio_content

    def get_cached_audio_path(
        self, text: str, voice_id: str, speaking_rate: float = 1.0
    ) -> str:
        """Get the cached audio file path for given text and voice."""
        # Create a hash of the text, voice, and speaking rate for filename
        content_hash = hashlib.md5(
            f"{voice_id}:{text}:{speaking_rate}".encode("utf-8")
        ).hexdigest()
        return os.path.join(self.segments_dir, f"{voice_id}_{content_hash}.mp3")

    def synthesize_segment(
        self, text: str, voice_type: str, language_code: str, speaking_rate: float = 1.0, teacher_language: str = None, *, variety: str
    ) -> str:
        """
        Synthesize a single text segment and cache it.

        Returns:
            Path to the generated MP3 file
        """
        voice_config = self.get_voice_config(voice_type, language_code, teacher_language, variety=variety)
        voice_id = voice_config["name"]

        # Check if we already have this audio cached. The cache needs no variety
        # of its own: the voice id it hashes already carries the locale, so the
        # same sentence in nl-BE and nl-NL lands in two different files.
        cached_path = self.get_cached_audio_path(text, voice_id, speaking_rate)
        if os.path.exists(cached_path):
            log(f"Using cached audio for: {text[:50]}...")
            return cached_path

        # Generate new audio
        log(
            f"Generating TTS for ({voice_type}) at {speaking_rate}x speed: {text[:50]}..."
        )
        audio_content = self.text_to_speech(text, voice_config, speaking_rate)

        # Save to cache
        with open(cached_path, "wb") as f:
            f.write(audio_content)

        return cached_path

    def _synthesize_script_to_file(self, script, output_path, language_code, teacher_language_code, cefr_level=None, on_progress=None, *, variety):
        """Shared logic: the script said (say_script), exported to output_path."""
        self.say_script(
            script, language_code, teacher_language_code, cefr_level, on_progress, variety=variety
        ).export(output_path, format="mp3")
        log(f"Generated audio: {output_path}")
        return output_path

    def say_script(self, script, language_code, teacher_language_code, cefr_level=None, on_progress=None, *, variety):
        """The script said: parse it, synthesize its lines (the segment cache
        has those voiced before), and join them with its silences, in memory."""
        # parse_script skips a line whose label no voice says. The generator
        # refuses such scripts, but every script reaches audio through here, so
        # here a lesson missing lines fails instead of playing (lesson 1396
        # played no dialogue).
        labels = unknown_speaker_labels(script)
        if labels:
            raise ValueError(f"Script has lines labeled {labels}, which no voice says")
        segments = parse_script(script, with_speed=True)
        audio_segments = []

        speech_segments = [s for s in segments if s[0] != "silence"]
        total_speech_segments = len(speech_segments)
        current_speech_segment = 0

        # Determine speaking rate based on CEFR level
        speaking_rate = 1.0
        if cefr_level and cefr_level in ("A0", "A1", "A2"):
            speaking_rate = 0.9

        # (voice, text, clip, seconds of silence after it); None for a silence line
        said = []
        for voice_type, text, silence_duration, slow in segments:
            if voice_type == "silence":
                said.append((None, None, None, silence_duration))
            else:
                current_speech_segment += 1
                if on_progress:
                    on_progress(current_speech_segment, total_speech_segments, voice_type)

                rate = speaking_rate if voice_type in ["man", "woman", "teacherl2"] else 1.0
                if slow and voice_type in ["man", "woman", "teacherl2"]:
                    # A word said slowly so a beginner can hear its sounds: slowing
                    # the whole word keeps it natural, which saying it in syllables
                    # with TTS does not ("ka.ka. fee.fee").
                    rate = SLOW_SPEAKING_RATE
                audio_path = self.synthesize_segment(
                    text, voice_type, language_code, rate, teacher_language_code, variety=variety
                )
                said.append((voice_type, text, AudioSegment.from_mp3(audio_path), silence_duration))

        for clip, silence_after in evened(said):
            if clip is not None:
                audio_segments.append(clip)
            if silence_after > 0:
                audio_segments.append(AudioSegment.silent(duration=silence_after * 1000))

        if audio_segments:
            combined_audio = audio_segments[0]
            for segment in audio_segments[1:]:
                combined_audio += segment
        else:
            combined_audio = AudioSegment.silent(duration=1000)
        return combined_audio

    def generate_lesson_audio(self, audio_lesson_meaning_id, teacher_language_code, script, language_code, cefr_level=None, on_progress=None, *, variety):
        """Generate audio for a meaning lesson. Path is keyed on the AudioLessonMeaning row id so distinct rows (e.g. regenerated under a newer prompt) don't overwrite each other's file."""
        output_path = os.path.join(self.lessons_dir, f"meaning-{audio_lesson_meaning_id}-{teacher_language_code}.mp3")
        return self._synthesize_script_to_file(script, output_path, language_code, teacher_language_code, cefr_level, on_progress, variety=variety)

    def generate_dialogue_audio(self, dialogue_id, teacher_language_code, script, language_code, cefr_level=None, on_progress=None, *, variety):
        """Generate audio for a dialogue lesson."""
        output_path = os.path.join(self.lessons_dir, f"dialogue-{dialogue_id}-{teacher_language_code}.mp3")
        return self._synthesize_script_to_file(script, output_path, language_code, teacher_language_code, cefr_level, on_progress, variety=variety)

    def get_audio_duration(self, audio_path: str) -> int:
        """Get the duration of an audio file in seconds."""
        try:
            audio = AudioSegment.from_mp3(audio_path)
            return int(audio.duration_seconds)
        except Exception as e:
            log(f"Warning: Could not get audio duration from {audio_path}: {str(e)}")
            log("Falling back to estimated duration based on file size")

            # Fallback: estimate duration based on file size
            # Typical MP3 bitrate is around 128 kbps for speech
            # File size in bytes / (bitrate in bits per second / 8) = duration in seconds
            try:
                file_size_bytes = os.path.getsize(audio_path)
                # Estimate: 128 kbps = 16 KB/s, but Google TTS usually uses lower bitrates
                # Use conservative estimate of 12 KB/s for speech
                estimated_duration = file_size_bytes / (12 * 1024)  # 12 KB/s
                return max(1, int(estimated_duration))  # At least 1 second
            except Exception as fallback_error:
                log(f"Error in fallback duration calculation: {str(fallback_error)}")
                # Return a reasonable default for a single word lesson segment
                return 3
