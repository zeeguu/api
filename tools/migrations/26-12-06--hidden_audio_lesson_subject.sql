-- The situations and topics a learner removed from their past ones are told
-- apart: removing the topic "Travel" no longer hides the situation "Travel".
-- The table is renamed for it (a situation is one type of subject), and gets
-- the lesson type. A row from before hid the wording in both lists, so it
-- becomes one row for each, and nothing hidden comes back.
RENAME TABLE hidden_audio_lesson_situation TO hidden_audio_lesson_subject;

ALTER TABLE hidden_audio_lesson_subject
  DROP FOREIGN KEY fk_hidden_situation_user,
  DROP FOREIGN KEY fk_hidden_situation_language;

ALTER TABLE hidden_audio_lesson_subject
  ADD COLUMN lesson_type VARCHAR(20) NOT NULL DEFAULT 'situation' AFTER language_id,
  DROP INDEX uq_hidden_situation_user_lang_raw,
  ADD CONSTRAINT uq_hidden_subject_user_lang_type_raw UNIQUE (user_id, language_id, lesson_type, raw_suggestion),
  ADD CONSTRAINT fk_hidden_subject_user FOREIGN KEY (user_id) REFERENCES user(id) ON DELETE CASCADE,
  ADD CONSTRAINT fk_hidden_subject_language FOREIGN KEY (language_id) REFERENCES language(id);

INSERT INTO hidden_audio_lesson_subject (user_id, language_id, lesson_type, raw_suggestion, created_at)
  SELECT user_id, language_id, 'topic', raw_suggestion, created_at
  FROM hidden_audio_lesson_subject
  WHERE lesson_type = 'situation';

ALTER TABLE hidden_audio_lesson_subject ALTER COLUMN lesson_type DROP DEFAULT;
