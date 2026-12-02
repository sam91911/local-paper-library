CREATE TABLE inbox_seen (
    account_id BIGINT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    item_kind TEXT NOT NULL,
    item_id BIGINT NOT NULL,
    item_version TEXT NOT NULL,
    PRIMARY KEY (account_id,item_kind,item_id)
);

CREATE TABLE default_skill_override (
    id INTEGER PRIMARY KEY CHECK (id=1),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    markdown TEXT NOT NULL,
    revision INTEGER NOT NULL
);
