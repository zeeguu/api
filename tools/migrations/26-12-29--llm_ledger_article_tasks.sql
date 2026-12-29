-- The LLM ledger (docs ADR 054) labels the article work: the crawl's
-- assessment, simplification, and the cleanup of uploads. New values go at the
-- end of the ENUM, in both ledger tables. Run before the deploy: the schema
-- check stops it otherwise.
ALTER TABLE llm_failure
    MODIFY COLUMN task ENUM('unlabeled', 'meaning_lesson', 'dialogue_lesson', 'a0_dialogue_lesson', 'lesson_correctness',
                            'article_assessment', 'article_simplification', 'upload_cleanup') NOT NULL;
ALTER TABLE llm_daily_call_stats
    MODIFY COLUMN task ENUM('unlabeled', 'meaning_lesson', 'dialogue_lesson', 'a0_dialogue_lesson', 'lesson_correctness',
                            'article_assessment', 'article_simplification', 'upload_cleanup') NOT NULL;
