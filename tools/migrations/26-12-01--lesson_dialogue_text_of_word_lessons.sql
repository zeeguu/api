-- A word (meaning) lesson's dialogue can be read too, as a dialogue lesson's
-- can: each word of a Vocabulary lesson has a dialogue of its own. A
-- lesson_dialogue_text belongs to either a dialogue lesson or a word lesson:
-- exactly one of audio_lesson_dialogue_id and audio_lesson_meaning_id is set
-- (LessonDialogueText.find_or_create). Deleting the lesson deletes the text,
-- not its Source, which the learners' bookmarks keep pointing at.

ALTER TABLE lesson_dialogue_text
    MODIFY audio_lesson_dialogue_id INT NULL,
    ADD COLUMN audio_lesson_meaning_id INT NULL,
    ADD UNIQUE KEY lesson_dialogue_text_meaning_unique (audio_lesson_meaning_id),
    ADD CONSTRAINT fk_lesson_dialogue_text_meaning FOREIGN KEY (audio_lesson_meaning_id)
        REFERENCES audio_lesson_meaning (id) ON DELETE CASCADE;
