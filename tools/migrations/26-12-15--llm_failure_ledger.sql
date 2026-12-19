-- The LLM failure ledger (docs ADR 054): every failure in full, every call in
-- daily totals, both per AI generator (model + prompt version).

-- 1. ai_generator gets the unique key it always meant to have. One duplicate
--    exists: 63 is a second (claude-sonnet-5-5, v4) next to 62. On
--    2026-12-15 only example_sentence used it (3 rows); every column that
--    points to ai_generator is repointed anyway, so the DELETE cannot fail on
--    a row added since.
UPDATE example_sentence SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE example_generation_attempt SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE meaning_alternative SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE audio_lesson_meaning SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE audio_lesson_dialogue SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE audio_lesson_dialogue SET dialogue_ai_generator_id = 62 WHERE dialogue_ai_generator_id = 63;
UPDATE level_adapted_article_text SET ai_generator_id = 62 WHERE ai_generator_id = 63;
UPDATE grammar_correction_log SET simplification_ai_generator_id = 62 WHERE simplification_ai_generator_id = 63;
UPDATE grammar_correction_log SET correction_ai_generator_id = 62 WHERE correction_ai_generator_id = 63;
UPDATE meaning SET frequency_model_id = 62 WHERE frequency_model_id = 63;
UPDATE article SET simplification_ai_generator_id = 62 WHERE simplification_ai_generator_id = 63;
DELETE FROM ai_generator WHERE id = 63;

-- On a generated column, not on prompt_version: a unique key lets NULLs
-- repeat, and (model, NULL) is the generator of every unlabeled call.
ALTER TABLE ai_generator
    ADD COLUMN prompt_version_key VARCHAR(255) COLLATE utf8mb4_unicode_ci
        AS (IFNULL(prompt_version, '')) STORED NOT NULL,
    ADD UNIQUE KEY uq_ai_generator_model_prompt (model_name, prompt_version_key);

-- 2. One row per failure, never pruned.
CREATE TABLE llm_failure (
    id INT NOT NULL AUTO_INCREMENT,
    created_at DATETIME NOT NULL,
    task ENUM('unlabeled', 'meaning_lesson', 'dialogue_lesson', 'a0_dialogue_lesson', 'lesson_correctness') NOT NULL,
    ai_generator_id INT NOT NULL,
    kind ENUM('timed_out', 'provider_error', 'rejected_by_us') NOT NULL,
    failed_check ENUM('answer_markers', 'language', 'speaker_labels', 'lesson_correctness', 'not_a_script') DEFAULT NULL,
    attempt INT DEFAULT NULL,
    max_attempts INT DEFAULT NULL,
    we_stopped_asking TINYINT(1) DEFAULT NULL,
    task_run_id CHAR(32) DEFAULT NULL,
    detail TEXT,
    output MEDIUMTEXT,
    user_id INT DEFAULT NULL,
    subject_id INT DEFAULT NULL,
    PRIMARY KEY (id),
    KEY ix_llm_failure_task_created_at (task, created_at),
    KEY ix_llm_failure_task_run_id (task_run_id),
    CONSTRAINT fk_llm_failure_ai_generator FOREIGN KEY (ai_generator_id) REFERENCES ai_generator (id),
    CONSTRAINT fk_llm_failure_user FOREIGN KEY (user_id) REFERENCES user (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 3. One row per day, task, AI generator and outcome, holding running totals.
--    Each call adds to its row in one INSERT ... ON DUPLICATE KEY UPDATE,
--    which needs the unique key.
CREATE TABLE llm_daily_call_stats (
    id INT NOT NULL AUTO_INCREMENT,
    day DATE NOT NULL,
    task ENUM('unlabeled', 'meaning_lesson', 'dialogue_lesson', 'a0_dialogue_lesson', 'lesson_correctness') NOT NULL,
    ai_generator_id INT NOT NULL,
    outcome ENUM('answered', 'timed_out', 'provider_error') NOT NULL,
    calls INT NOT NULL DEFAULT 0,
    input_tokens BIGINT NOT NULL DEFAULT 0,
    output_tokens BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (id),
    UNIQUE KEY uq_llm_daily_call_stats (day, task, ai_generator_id, outcome),
    CONSTRAINT fk_llm_daily_call_stats_ai_generator FOREIGN KEY (ai_generator_id) REFERENCES ai_generator (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
