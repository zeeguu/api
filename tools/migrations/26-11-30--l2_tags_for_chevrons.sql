-- A0 lessons quote learned-language words in Teacher lines as <l2>kaffe</l2>,
-- no longer «kaffe» (A0 prompt v6, lesson_script.spoken_line): « » are
-- quotation marks in French, Russian, Danish..., so they could not mark the
-- learned language in word lessons above A0. The code reads only <l2> now,
-- so the A0 scripts and challenges stored with chevrons are converted. On
-- 30 Nov 2026: 19 A0 marked scripts and 9 challenges; no lesson above A0 and
-- no expanded script had any. Only A0 rows: in a lesson above A0, « » are
-- quotation marks and stay. A data migration: run it once both API
-- containers run the new code (until then the old one can still write «»).
-- Safe to run again.

SET NAMES utf8mb4;

UPDATE audio_lesson_dialogue
SET marked_script = REPLACE(REPLACE(marked_script, '«', '<l2>'), '»', '</l2>')
WHERE builds_on_history = 1 AND marked_script LIKE '%«%';

UPDATE audio_challenge c
JOIN audio_lesson_dialogue d ON d.id = c.dialogue_id AND d.builds_on_history = 1
SET c.setup = REPLACE(REPLACE(c.setup, '«', '<l2>'), '»', '</l2>'),
    c.prompt = REPLACE(REPLACE(c.prompt, '«', '<l2>'), '»', '</l2>'),
    c.answer = REPLACE(REPLACE(c.answer, '«', '<l2>'), '»', '</l2>');
