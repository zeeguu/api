-- Where a news story matters (local / national / international), from the
-- crawl-time LLM. One row per article; no row = not assessed. A side table
-- because adding a column to article rebuilds the 12GB table on MySQL 5.7.
-- The News feed ranks local stories lower.
CREATE TABLE article_news_scope (
    article_id INT NOT NULL PRIMARY KEY,
    scope ENUM('local', 'national', 'international') NOT NULL,
    detected_at DATETIME,
    FOREIGN KEY (article_id) REFERENCES article(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8 COLLATE=utf8_bin;
