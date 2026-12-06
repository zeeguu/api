-- #1043: "learned" split in two. learned_time stays "done studying this word",
-- set at the word's top level for this learner (FourLevelsPerWord.top_level);
-- these say what was learned and when:
--   learned_time_receptive: passed the top recognition level (3)
--   learned_time_productive: passed level 4 with a production answer
-- Both are kept when both happen.
--
-- Run at a quiet time. The ALTER rebuilds user_word, and the backfill reads
-- the whole exercise table. To keep locks on user_word short, the words to
-- fill in are worked out first into a temporary table (READ COMMITTED: no
-- shared locks on the rows read), then user_word is updated by a join.

ALTER TABLE user_word
    ADD COLUMN learned_time_receptive DATETIME NULL DEFAULT NULL,
    ADD COLUMN learned_time_productive DATETIME NULL DEFAULT NULL;

-- Backfill: only learned_time_productive, for words learned with a production
-- answer answered correctly at or before learned_time. When they passed
-- level 3 was never recorded, so only the moment they were learned can be
-- filled in.
--
-- learned_time_receptive stays NULL for every existing word. Receptive
-- learning as a deliberate kind starts with this deploy: before 28 Nov 2026
-- (6577e544) any correct answer at level 4 learned a word, and before the
-- levels scheduler words were learned through recognition exercises under
-- other rules. Calling those "receptive" would claim something we don't know.
--
-- Production sources: ExerciseSource.PRODUCTION, plus 'Verbal Flashcards'
-- (saying the word aloud; May-Oct 2026). Not the OrderWords_* types: they test
-- the order of a sentence, not a word on its own. The other names in
-- exercise_source (checked on production, Dec 2026) are all recognition.

SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED;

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

UPDATE user_word uw
JOIN learned_productively p ON p.user_word_id = uw.id
SET uw.learned_time_productive = uw.learned_time;

DROP TEMPORARY TABLE learned_productively;
