-- The trust row of an article (ContentTrust). Run after 26-12-31-a.
--
-- On MySQL 5.7 this rebuilds `article` (~12 GB): tens of minutes, and disk
-- space for a second copy. INPLACE + LOCK=NONE keeps the site readable and
-- writable meanwhile, and fails at once rather than fall back to a copy that
-- blocks writes. It allows a foreign key only with foreign_key_checks off;
-- the column starts out all NULL, so there is nothing to check.
--
-- If it hangs before it starts, look in SHOW PROCESSLIST for "Waiting for
-- table metadata lock": a long-running query on `article` is in the way, and
-- every later query on it queues up behind this one.
SET SESSION foreign_key_checks = 0;

ALTER TABLE article
    ADD COLUMN content_trust_id INT(11) DEFAULT NULL,
    ADD UNIQUE KEY uq_article_content_trust (content_trust_id),
    ADD CONSTRAINT fk_article_content_trust FOREIGN KEY (content_trust_id)
        REFERENCES content_trust (id) ON DELETE SET NULL,
    ALGORITHM=INPLACE, LOCK=NONE;

SET SESSION foreign_key_checks = 1;
