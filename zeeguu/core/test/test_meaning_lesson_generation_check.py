"""A meaning lesson script is checked before it is stored, rewritten once when
the check finds problems, and refused when the pair itself is wrong."""
from unittest.mock import patch

import pytest

from zeeguu.core.audio_lessons import script_generator
from zeeguu.core.audio_lessons.script_generator import LessonNotCorrect, generate_lesson_script

SENSE = {"line": 6, "text": "Woman: Sådan gør du det?", "kind": "sense", "issue": "how is hvordan"}
UNNATURAL = {"line": 7, "text": "Man: Sådan.", "kind": "unnatural", "issue": "stilted"}
TRANSLATION = {"line": 0, "text": None, "kind": "translation", "issue": "not 'how'"}


def marked(n, answers=8):
    """A v7 script, the nth the fake model wrote: one marker per answer."""
    return "TeacherL2: Sådan\n" + "".join(
        f"Teacher: Say, this is how {n}.\nMan: Sådan {n}. [answer]\n" for _ in range(answers)
    ).strip()


def run(verdicts, context="Sådan bruger en ekspert mindre tid på sin telefon", pair_is_wrong=True,
        scripts=marked):
    """Generate with the LLM and the checker replaced; returns the result (or
    the exception) and the prompts the generator was given. scripts(n): the
    nth script the model writes."""
    prompts = []
    run.judged_scripts = []

    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return scripts(len(prompts)), "fake-model"

    judged = iter(verdicts)

    def judge(service, lesson):
        run.judged_scripts.append(lesson.script)
        verdict = next(judged)
        if isinstance(verdict, Exception):
            raise verdict
        return ("fail" if verdict else "pass"), verdict

    pair_asked = []

    def second_opinion_on_meaning(service, lesson):
        pair_asked.append(lesson.word)

        from zeeguu.core.llm_services.translation_validator import ValidationResult

        return ValidationResult(is_valid=not pair_is_wrong, reason="test")

    with patch(
        "zeeguu.core.audio_lessons.lesson_correctness_check.second_opinion_on_meaning", second_opinion_on_meaning
    ), patch.object(script_generator, "generate_script_in_languages", generate), patch(
        "zeeguu.core.audio_lessons.lesson_correctness_check.judge_lesson", judge
    ), patch("zeeguu.core.llm_services.deepseek_service.DeepSeekService", lambda: None):
        try:
            result = generate_lesson_script("Sådan", "How", "da", "en", context=context)
        except LessonNotCorrect as e:
            result = e
    run.pair_asked = pair_asked
    return result, prompts


def test_a_passing_script_is_kept_and_the_prompt_carries_the_sentence():
    result, prompts = run([[]])
    assert result.marked == marked(1)
    assert result.prompt_version == "meaning_lesson-v8"
    assert '"Sådan bruger en ekspert mindre tid på sin telefon"' in prompts[0]


def test_minor_problems_do_not_block():
    result, prompts = run([[UNNATURAL]])
    assert result.marked == marked(1)
    assert len(prompts) == 1


def test_a_failing_script_is_rewritten_with_the_findings():
    result, prompts = run([[SENSE], []])
    assert result.marked == marked(2)
    assert "Woman: Sådan gør du det?: how is hvordan" in prompts[1]


def test_a_script_still_wrong_after_the_rewrite_is_refused():
    result, prompts = run([[SENSE], [SENSE]])
    assert isinstance(result, LessonNotCorrect)
    assert len(prompts) == 2


def test_a_confirmed_wrong_pair_is_refused_without_a_rewrite():
    result, prompts = run([[TRANSLATION]])
    assert isinstance(result, LessonNotCorrect)
    assert result.about_the_data
    assert len(prompts) == 1


def test_an_unconfirmed_pair_complaint_is_rewritten_like_any_problem():
    result, prompts = run([[TRANSLATION], []], pair_is_wrong=False)
    assert result.marked == marked(2)
    assert run.pair_asked == ["Sådan"]


def test_an_unconfirmed_pair_complaint_never_marks_the_data():
    result, _ = run([[TRANSLATION], [TRANSLATION]], pair_is_wrong=False)
    assert isinstance(result, LessonNotCorrect)
    assert not result.about_the_data
    assert run.pair_asked == ["Sådan"]  # asked once, not per attempt


def test_without_a_sentence_a_pair_complaint_cannot_be_confirmed():
    result, prompts = run([[TRANSLATION], [TRANSLATION]], context=None)
    assert isinstance(result, LessonNotCorrect)
    assert not result.about_the_data
    assert run.pair_asked == []
    assert len(prompts) == 2


def test_an_unavailable_checker_lets_the_script_through():
    result, _ = run([Exception("DeepSeek API timeout")])
    assert result.marked == marked(1)


def test_without_a_sentence_the_prompt_says_so():
    _, prompts = run([[]], context=None)
    assert "is not available" in prompts[0]


def test_a_refusal_to_write_reaches_the_caller_as_itself():
    # Not wrapped in a generic Exception: the daily lesson leaves such a word
    # out and records it, where any other error fails the whole lesson.
    def decline(prompt, **kwargs):
        raise script_generator.NotAScript("it said: 'amenaza means threat, not hot'")

    with patch.object(script_generator, "generate_script_in_languages", decline):
        with pytest.raises(script_generator.NotAScript):
            generate_lesson_script("amenaza", "hot", "es", "en", context="La amenaza es real.")


def test_the_stored_script_is_the_expansion_and_the_check_reads_it():
    # The check reads what is said, as it read v6's scripts: each answer
    # after its time to answer, said twice, and no [answer] it might quote
    result, _ = run([[]])
    assert "[answer]" not in result.script
    assert result.script.count("Man: Sådan 1. [3 seconds]") == 16
    assert "TeacherL2: Sådan [1 seconds]" in result.script
    assert run.judged_scripts == [result.script]


def test_v8_quotes_in_l2_tags_said_in_pieces_and_checked_whole():
    # Each voice says its piece; the check reads the sentence as written
    script = lambda n: "Teacher: The most common way to say it is <l2>sådan</l2>, but not here.\n" + marked(n)
    result, _ = run([[]], scripts=script)
    assert "Teacher: The most common way to say it is [0 seconds]\nTeacherL2: sådan, [0 seconds]" in result.script
    assert "Teacher: The most common way to say it is <l2>sådan</l2>, but not here. [1 seconds]" in run.judged_scripts[0]
    assert "<l2>" not in result.script


def test_a_script_without_its_markers_is_rewritten_before_it_is_checked():
    result, prompts = run([[]], scripts=lambda n: marked(n, answers=0 if n == 1 else 8))
    assert result.marked == marked(2)
    assert "only 0 lines end with [answer]" in prompts[1]
    assert len(run.judged_scripts) == 1


def test_a_script_twice_without_its_markers_reaches_the_caller_as_itself():
    # The daily lesson leaves the word out, where any other error fails it
    from zeeguu.core.audio_lessons.lesson_script.expand import MarkupError

    with pytest.raises(MarkupError):
        run([], scripts=lambda n: marked(n, answers=0))
    assert run.judged_scripts == []
