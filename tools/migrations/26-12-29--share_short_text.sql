-- Links to a learner's short text: zeeguu.org/text/<code>.
--
-- The code sits on the learner's own row, written only when they tap Share:
-- when they remove the text, the row goes and the link stops working, also if
-- other learners still have the same text. user_short_text is utf8_bin, so
-- codes compare case-sensitively.
ALTER TABLE user_short_text
    ADD COLUMN share_code VARCHAR(16) DEFAULT NULL,
    ADD UNIQUE KEY user_short_text_share_code (share_code);

-- The public page's translation cache holds words of short texts too: a row
-- belongs to an article or to a short text. NULLs never collide in a unique
-- key, so each kind is deduplicated by its own.
ALTER TABLE public_translation
    MODIFY COLUMN article_id INT NULL,
    ADD COLUMN short_text_id INT DEFAULT NULL AFTER article_id,
    ADD UNIQUE KEY uq_public_translation_text_position
        (short_text_id, part, paragraph_i, sent_i, token_i, total_tokens, partner_token_i, to_language_id),
    ADD CONSTRAINT fk_public_translation_short_text
        FOREIGN KEY (short_text_id) REFERENCES short_text(id) ON DELETE CASCADE;
