-- Situations (and topics) a learner removed from the situation picker in the
-- daily lessons settings. Hides them from the picker only (GET
-- /audio_lesson_situations); their lessons stay in Past Lessons. Choosing one
-- again for the daily lessons (configure_daily_subscription) deletes its row.
CREATE TABLE hidden_audio_lesson_situation (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL,
  language_id INT NOT NULL,
  raw_suggestion VARCHAR(128) NOT NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT uq_hidden_situation_user_lang_raw UNIQUE (user_id, language_id, raw_suggestion),
  CONSTRAINT fk_hidden_situation_user FOREIGN KEY (user_id) REFERENCES user(id) ON DELETE CASCADE,
  CONSTRAINT fk_hidden_situation_language FOREIGN KEY (language_id) REFERENCES language(id)
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
