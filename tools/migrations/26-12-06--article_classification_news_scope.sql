-- Where a news story matters, from the crawl-time LLM (NEWS_SCOPE field of the
-- assessment prompt). National is the default and gets no row; the News feed
-- ranks LOCAL_NEWS lower. Values appended at the end of the enum, so MySQL 5.7
-- changes only the table definition and does not rebuild the table.
ALTER TABLE article_classification
MODIFY classification_type
    ENUM('DISTURBING', 'NEGATIVE_NEWS', 'LOCAL_NEWS', 'INTERNATIONAL_NEWS')
    COLLATE utf8_bin NOT NULL;
