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
    phase TEXT NOT NULL CHECK (phase IN ('held','committed','maintenance','released','expired')),
    PRIMARY KEY (pool, grip)
);
CREATE INDEX IF NOT EXISTS extents_live ON extents(pool, lo, hi) WHERE phase IN ('held','committed','maintenance');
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
CREATE TABLE IF NOT EXISTS clearances (
    pool TEXT NOT NULL REFERENCES tips(pool),
    request TEXT NOT NULL,
    lo BIGINT NOT NULL CHECK (lo >= 0),
    hi BIGINT NOT NULL CHECK (hi > lo),
    start_ms BIGINT NOT NULL,
    end_ms BIGINT NOT NULL CHECK (end_ms > start_ms),
    status TEXT NOT NULL CHECK (status IN ('open', 'closed')),
    result TEXT CHECK (result IS NULL OR result IN ('vacant', 'blocked')),
    blocking JSONB NOT NULL DEFAULT '[]'::jsonb,
    vacated JSONB NOT NULL DEFAULT '[]'::jsonb,
    sequence BIGINT NOT NULL,
    PRIMARY KEY (pool, request)
);
CREATE INDEX IF NOT EXISTS clearances_open ON clearances(pool, lo, hi) WHERE status = 'open';
ALTER TABLE extents DROP CONSTRAINT IF EXISTS extents_phase_check;
ALTER TABLE extents ADD CONSTRAINT extents_phase_check
    CHECK (phase IN ('held','committed','maintenance','released','expired'));
ALTER TABLE clearances ADD COLUMN IF NOT EXISTS vacated JSONB NOT NULL DEFAULT '[]'::jsonb;
INSERT INTO tips(pool) VALUES ('shelf'), ('deep') ON CONFLICT DO NOTHING;
