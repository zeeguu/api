-- #1043: "learned" split in two. learned_time stays "done studying this word",
-- set at the word's top level for this learner (FourLevelsPerWord.top_level);
-- these say what was learned and when:
--   learned_receptive_time: passed the top recognition level (3)
--   learned_productive_time: passed level 4 with a production answer
-- Both are kept when both happen.
--
-- Run at a quiet time. The ALTER rebuilds user_word, and the backfill reads
-- the whole exercise table. To keep locks on user_word short, the words to
-- fill in are worked out first into temporary tables (READ COMMITTED: no
-- shared locks on the rows read), then user_word is updated by a join.

ALTER TABLE user_word
    ADD COLUMN learned_receptive_time DATETIME NULL DEFAULT NULL,
    ADD COLUMN learned_productive_time DATETIME NULL DEFAULT NULL;

-- Backfill for the words learned so far. When they passed level 3 was never
-- recorded, so only the moment they were learned can be filled in.

SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED;

-- 1. Productive: learned, with a production answer answered correctly at or
--    before learned_time. Since the "only a production answer learns it"
--    rule, that answer is what learned it; before, it is the best evidence
--    there is. learned_receptive_time stays NULL: they did pass level 3, but
--    when is unknown.
--    Production sources: ExerciseSource.PRODUCTION, plus 'Verbal Flashcards'
--    (saying the word aloud; May-Oct 2026). Not the OrderWords_* types: they
--    test the order of a sentence, not a word on its own. The other names in
--    exercise_source (checked on production, Dec 2026) are all recognition.
CREATE TEMPORARY TABLE learned_productively (user_word_id INT PRIMARY KEY)
SELECT uw.id AS user_word_id
FROM user_word uw
WHERE uw.learned_time IS NOT NULL
  AND EXISTS (
      SELECT 1 FROM exercise e
      JOIN exercise_source es ON es.id = e.source_id
      JOIN exercise_outcome eo ON eo.id = e.outcome_id
      WHERE e.user_word_id = uw.id
        AND e.time <= uw.learned_time
        AND es.source IN ('Cloze_L1_to_L2', 'Spell_What_You_Hear',
                          'Recall_L2W_from_L1W_no_hints', 'Flashcard_L2W_from_L1W',
                          'Verbal Flashcards')
        AND eo.outcome IN ('C', 'Correct')
  );

-- 2. Receptive: learned through exercises, none of them a correct production
--    answer: a learner who practiced recognition only, or from before the rule.
CREATE TEMPORARY TABLE learned_receptively (user_word_id INT PRIMARY KEY)
SELECT uw.id AS user_word_id
FROM user_word uw
WHERE uw.learned_time IS NOT NULL
  AND uw.id NOT IN (SELECT user_word_id FROM learned_productively)
  AND EXISTS (SELECT 1 FROM exercise e WHERE e.user_word_id = uw.id);

UPDATE user_word uw
JOIN learned_productively p ON p.user_word_id = uw.id
SET uw.learned_productive_time = uw.learned_time;

UPDATE user_word uw
JOIN learned_receptively r ON r.user_word_id = uw.id
SET uw.learned_receptive_time = uw.learned_time;

DROP TEMPORARY TABLE learned_productively;
DROP TEMPORARY TABLE learned_receptively;

-- 3. Learned with no exercise at all (old data, merges): both stay NULL, as
--    nothing says which kind it was.
