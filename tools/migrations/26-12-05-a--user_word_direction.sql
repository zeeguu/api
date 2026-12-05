-- #1043: a word can be practiced only to understand (recognition), not to say.
-- NULL direction is "say", as every word was until now; direction_source says
-- who decided it, so a later learner choice is never overwritten by lessons.
-- See zeeguu/core/model/word_direction.py.

ALTER TABLE user_word
    ADD COLUMN direction ENUM('say','understand') NULL DEFAULT NULL,
    ADD COLUMN direction_source ENUM('lesson','check','learner') NULL DEFAULT NULL;
