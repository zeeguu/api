-- The settings a daily lesson was made with, to tell whether regenerating it
-- would make a different lesson.
ALTER TABLE daily_audio_lesson
    ADD COLUMN made_with JSON NULL
        COMMENT 'Learner settings the lesson was made with (lesson_regeneration.settings_for)';

-- One row per daily lesson made: what the daily regeneration limit counts
-- (deleting a lesson keeps its row, so it cannot reset the limit).
CREATE TABLE daily_lesson_generation_log (
    id INT NOT NULL AUTO_INCREMENT,
    user_id INT NOT NULL,
    language_id INT NOT NULL,
    daily_audio_lesson_id INT NULL,
    kind ENUM('nightly', 'requested', 'regeneration') NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY ix_daily_lesson_generation_log_user_created (user_id, created_at),
    CONSTRAINT fk_daily_lesson_generation_log_user
        FOREIGN KEY (user_id) REFERENCES user (id) ON DELETE CASCADE,
    CONSTRAINT fk_daily_lesson_generation_log_language
        FOREIGN KEY (language_id) REFERENCES language (id),
    CONSTRAINT fk_daily_lesson_generation_log_lesson
        FOREIGN KEY (daily_audio_lesson_id) REFERENCES daily_audio_lesson (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
