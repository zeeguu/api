-- OAuth 2.1 tables for external app access (e.g. Claude MCP connector).
-- Tokens and authorization codes are stored as SHA-256 hex digests (64 chars);
-- raw values are never persisted.

CREATE TABLE oauth_app_session (
    id INT NOT NULL AUTO_INCREMENT,
    token_hash CHAR(64) NOT NULL,
    user_id INT NOT NULL,
    client_id VARCHAR(512) NOT NULL,
    client_name VARCHAR(255) NOT NULL,
    scope VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL,
    last_used_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_oauth_app_session_token_hash (token_hash),
    KEY ix_oauth_app_session_user_id (user_id),
    CONSTRAINT fk_oauth_app_session_user
        FOREIGN KEY (user_id) REFERENCES user (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE oauth_authorization_code (
    id INT NOT NULL AUTO_INCREMENT,
    code_hash CHAR(64) NOT NULL,
    user_id INT NOT NULL,
    client_id VARCHAR(512) NOT NULL,
    client_name VARCHAR(255) NOT NULL,
    redirect_uri VARCHAR(512) NOT NULL,
    scope VARCHAR(255) NOT NULL,
    code_challenge VARCHAR(128) NOT NULL,
    code_challenge_method VARCHAR(16) NOT NULL,
    created_at DATETIME NOT NULL,
    expires_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_oauth_authorization_code_code_hash (code_hash),
    KEY ix_oauth_authorization_code_user_id (user_id),
    CONSTRAINT fk_oauth_authorization_code_user
        FOREIGN KEY (user_id) REFERENCES user (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
