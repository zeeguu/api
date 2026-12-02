-- Word lessons whose opening line calls the learner "they" ("In the following
-- conversation they will hear the word"): prompts v2 to v8 described that line
-- in the third person, and the model sometimes said it as written. Deprecated,
-- AudioLessonMeaning.find() skips them and they are generated again under v9;
-- daily lessons that already include them keep playing as they are.
UPDATE audio_lesson_meaning
SET deprecated_at = NOW()
WHERE deprecated_at IS NULL
  AND (script LIKE '%they will hear%' OR script LIKE '%they''ll hear%');
