-- The settings a daily lesson was made with, to tell whether regenerating it
-- would make a different lesson; and when it was replaced, unheard, by a
-- regeneration (kept for the day's limit, left out of today and of history).
ALTER TABLE daily_audio_lesson
    ADD COLUMN made_with JSON NULL
        COMMENT 'Learner settings the lesson was made with (lesson_settings.settings_for)',
    ADD COLUMN replaced_at TIMESTAMP NULL DEFAULT NULL
        COMMENT 'Set when regenerated before being heard: hidden from today and history';
