-- Attach ContentTrust rows to articles with a nullable UNIQUE foreign key.
-- ON DELETE CASCADE cleans up an article's trust, signals, and reports when
-- the article is pruned or deleted, without altering the article table.
ALTER TABLE content_trust
    ADD COLUMN article_id INT(11) NULL AFTER example_sentence_id,
    ADD UNIQUE KEY uq_content_trust_article (article_id),
    ADD CONSTRAINT fk_content_trust_article FOREIGN KEY (article_id)
        REFERENCES article (id) ON DELETE CASCADE;
