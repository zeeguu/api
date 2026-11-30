-- Reading evidence (ADR 032): exclude from the practice queue words the
-- learner demonstrably reads without help. Both columns are written nightly by
-- tools/update_reading_evidence.py; for users with the reading_gate feature,
-- excluded words are unscheduled (UserWord.level stays intact) and re-enter
-- the unscheduled pool if later look-ups reopen the gate.
ALTER TABLE user_word
ADD COLUMN reading_log_odds FLOAT DEFAULT NULL
    COMMENT 'log-odds the word is known receptively, from reading; NULL = no evidence',
ADD COLUMN known_from_reading TINYINT(1) NOT NULL DEFAULT 0
    COMMENT 'reading_log_odds above the gate, and study_choice != study';
