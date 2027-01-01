-- How far a generated artifact has proven itself (ContentTrust): checks
-- passed, learners who used it without complaint, confirmations, reports.
-- One row per artifact, created at its first signal; no backfill, and no change
-- to the content tables. Each trusted artifact type gets a nullable UNIQUE
-- foreign key with ON DELETE CASCADE (MySQL allows multiple NULLs in a UNIQUE
-- key), so deleting an artifact in SQL or ORM cleans up its trust, signals,
-- and reports automatically.
CREATE TABLE content_trust (
    id INT(11) NOT NULL AUTO_INCREMENT,
    example_sentence_id INT(11) NULL,
    state ENUM('unverified', 'auto_verified', 'accepted', 'confirmed', 'rejected')
        NOT NULL DEFAULT 'unverified',
    log_odds FLOAT NOT NULL DEFAULT 0
        COMMENT 'probability it is good = 1 / (1 + e^-log_odds); within [-10, 10]',
    clean_uses INT NOT NULL DEFAULT 0 COMMENT 'distinct users',
    report_count INT NOT NULL DEFAULT 0 COMMENT 'distinct users',
    rejected_reason TEXT,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_content_trust_example_sentence (example_sentence_id),
    CONSTRAINT fk_content_trust_example_sentence FOREIGN KEY (example_sentence_id)
        REFERENCES example_sentence (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Each user counts once per kind of signal.
CREATE TABLE content_trust_user_signal (
    id INT(11) NOT NULL AUTO_INCREMENT,
    content_trust_id INT(11) NOT NULL,
    user_id INT(11) NOT NULL,
    signal_type ENUM('clean_use', 'confirmation') NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_content_trust_user_signal (content_trust_id, user_id, signal_type),
    CONSTRAINT fk_content_trust_user_signal_trust FOREIGN KEY (content_trust_id)
        REFERENCES content_trust (id) ON DELETE CASCADE,
    CONSTRAINT fk_content_trust_user_signal_user FOREIGN KEY (user_id)
        REFERENCES user (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Reports of any artifact, by its trust row. user_article_broken_report stays
-- as it is; article reports move here later.
CREATE TABLE user_content_broken_report (
    id INT(11) NOT NULL AUTO_INCREMENT,
    user_id INT(11) NOT NULL,
    content_trust_id INT(11) NOT NULL,
    report_time DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    reason TEXT,
    PRIMARY KEY (id),
    UNIQUE KEY uq_user_content_broken_report (user_id, content_trust_id),
    CONSTRAINT fk_user_content_broken_report_user FOREIGN KEY (user_id)
        REFERENCES user (id) ON DELETE CASCADE,
    CONSTRAINT fk_user_content_broken_report_trust FOREIGN KEY (content_trust_id)
        REFERENCES content_trust (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

-- Backfill existing misfit rejections so ExampleSentenceMisfit can be retired.
-- Safe to run before deploy; drop example_sentence_misfit after deploy once
-- no running process queries it anymore.
INSERT IGNORE INTO content_trust
    (example_sentence_id, state, log_odds, rejected_reason, updated_at)
SELECT example_sentence_id, 'rejected', -5.0, reason, created_at
FROM example_sentence_misfit;
