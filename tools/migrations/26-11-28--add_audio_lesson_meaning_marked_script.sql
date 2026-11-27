-- marked_script: a word (meaning) lesson's script as the model wrote it, with
-- [answer] markers (meaning_lesson v7, audio_lessons/lesson_script). The stored
-- script is its expansion at the default pace; expanded again from it, the
-- shared lesson can be said at a learner's own pace without asking the model
-- again. NULL for lessons written before v7: they stay as they are.
-- audio_lesson_meaning is small, so the rebuild MySQL 5.7 does here is short.

ALTER TABLE audio_lesson_meaning ADD COLUMN marked_script TEXT NULL;
