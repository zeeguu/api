-- Track which external OAuth/MCP client (e.g. "Claude", "ChatGPT") created an
-- exercise session so Activity History can show "via Claude" even if the user
-- later disconnects the app.
ALTER TABLE user_exercise_session
    ADD COLUMN client_name VARCHAR(64) NULL;
