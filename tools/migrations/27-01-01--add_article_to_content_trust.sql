-- Attach ContentTrust rows to articles with a nullable UNIQUE foreign key.
-- ON DELETE CASCADE cleans up an article's trust, signals, and reports when
-- the article is pruned or deleted, without altering the article table.
ALTER TABLE content_trust
    ADD COLUMN article_id INT(11) NULL AFTER example_sentence_id,
    ADD UNIQUE KEY uq_content_trust_article (article_id),
    ADD CONSTRAINT fk_content_trust_article FOREIGN KEY (article_id)
        REFERENCES article (id) ON DELETE CASCADE;

-- Backfill existing article reports into content_trust + user_content_broken_report
-- so UserArticleBrokenReport can be retired. Safe to run before deploy; drop
-- user_article_broken_report after deploy once no running process queries it.
INSERT IGNORE INTO content_trust
    (article_id, state, log_odds, report_count, rejected_reason, updated_at)
SELECT
    r.article_id,
    CASE
        WHEN SUM(t.user_id IS NOT NULL) > 0 OR COUNT(*) >= 2 THEN 'rejected'
        ELSE 'unverified'
    END,
    GREATEST(-10.0, -(SUM(t.user_id IS NOT NULL) * 5.0 + SUM(t.user_id IS NULL) * 1.5)),
    COUNT(*),
    CASE
        WHEN SUM(t.user_id IS NOT NULL) > 0 OR COUNT(*) >= 2 THEN MAX(r.reason)
        ELSE NULL
    END,
    MAX(r.report_time)
FROM user_article_broken_report r
LEFT JOIN teacher t ON t.user_id = r.user_id
GROUP BY r.article_id;

INSERT IGNORE INTO user_content_broken_report
    (user_id, content_trust_id, report_time, reason)
SELECT
    r.user_id,
    ct.id,
    r.report_time,
    r.reason
FROM user_article_broken_report r
JOIN content_trust ct ON ct.article_id = r.article_id;
