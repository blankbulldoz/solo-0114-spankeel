CREATE TABLE IF NOT EXISTS tips (
    pool TEXT PRIMARY KEY,
    sequence BIGINT NOT NULL DEFAULT 0,
    digest TEXT NOT NULL DEFAULT '',
    replays BIGINT NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS extents (
    pool TEXT NOT NULL REFERENCES tips(pool),
    grip TEXT NOT NULL,
    owner TEXT NOT NULL,
    lo BIGINT NOT NULL,
    hi BIGINT NOT NULL CHECK (hi > lo AND lo >= 0),
    alignment INTEGER NOT NULL CHECK (alignment > 0 AND lo % alignment = 0),
    deadline BIGINT NOT NULL,
    return_by BIGINT NOT NULL DEFAULT 0,
    work_token TEXT NOT NULL DEFAULT '',
    confirmed_late BOOLEAN NOT NULL DEFAULT FALSE,
    phase TEXT NOT NULL CHECK (phase IN ('held','committed','released','expired')),
    PRIMARY KEY (pool, grip)
);
ALTER TABLE extents ADD COLUMN IF NOT EXISTS return_by BIGINT NOT NULL DEFAULT 0;
ALTER TABLE extents ADD COLUMN IF NOT EXISTS work_token TEXT NOT NULL DEFAULT '';
ALTER TABLE extents ADD COLUMN IF NOT EXISTS confirmed_late BOOLEAN NOT NULL DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS extents_live ON extents(pool, lo, hi) WHERE phase IN ('held','committed');
CREATE INDEX IF NOT EXISTS extents_deadline ON extents(pool, deadline, grip) WHERE phase = 'held';
CREATE TABLE IF NOT EXISTS journal (
    pool TEXT NOT NULL REFERENCES tips(pool),
    sequence BIGINT NOT NULL,
    request TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    digest TEXT NOT NULL,
    body JSONB NOT NULL,
    origin TEXT NOT NULL,
    sent BOOLEAN NOT NULL,
    PRIMARY KEY (pool, sequence),
    UNIQUE (pool, request)
);
CREATE INDEX IF NOT EXISTS journal_outbox ON journal(pool, sequence) WHERE NOT sent;
INSERT INTO tips(pool) VALUES ('shelf'), ('deep') ON CONFLICT DO NOTHING;
