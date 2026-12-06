-- #1043: a word can be practiced only to understand (recognition), not to
-- produce. NULL direction is "produce", as every word was until now;
-- direction_source says who decided it: an A0 audio lesson, or (soon) an LLM
-- check when the word is added. See zeeguu/core/model/word_direction.py.

ALTER TABLE user_word
    ADD COLUMN direction ENUM('produce','understand') NULL DEFAULT NULL,
    ADD COLUMN direction_source ENUM('audio_lesson_a0','llm_check') NULL DEFAULT NULL;
