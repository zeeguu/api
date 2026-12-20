-- Reading evidence (ADR 032): exclude from the practice queue words the
-- learner demonstrably reads without help. Written nightly by
-- tools/update_reading_evidence.py; for users with the reading_gate feature,
-- scheduler queries filter words whose reading_log_odds clears the gate
-- (schedules and UserWord.level stay intact so reopening, threshold changes,
-- or toggling off take effect immediately).
ALTER TABLE user_word
ADD COLUMN reading_log_odds FLOAT DEFAULT NULL
    COMMENT 'log-odds the word is known receptively, from reading; NULL = no evidence';
