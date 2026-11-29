CREATE TABLE project_ssh_keys (
    account_id BIGINT PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    public_key BYTEA NOT NULL UNIQUE
);
