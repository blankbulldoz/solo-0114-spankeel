CREATE TABLE IF NOT EXISTS pools (
    pool TEXT PRIMARY KEY,
    capacity BIGINT NOT NULL,
    active TEXT NOT NULL CHECK (active IN ('flint', 'mica')),
    epoch BIGINT NOT NULL DEFAULT 1,
    policy TEXT NOT NULL DEFAULT 'address',
    settings_revision BIGINT NOT NULL DEFAULT 1,
    paused BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE TABLE IF NOT EXISTS operations (
    number BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pool TEXT NOT NULL REFERENCES pools(pool),
    action TEXT NOT NULL,
    details JSONB NOT NULL,
    occurred TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
INSERT INTO pools(pool, capacity, active) VALUES
    ('shelf',4096,'flint'), ('deep',8192,'mica') ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS bookings (
    number BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pool TEXT NOT NULL REFERENCES pools(pool),
    request TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    epoch BIGINT NOT NULL,
    not_before TIMESTAMPTZ NOT NULL,
    deadline TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','switched','cancelled','expired','superseded')),
    reason TEXT,
    switched_epoch BIGINT,
    sequence BIGINT,
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    resolved TIMESTAMPTZ,
    UNIQUE (pool, request),
    CHECK (deadline > not_before)
);
CREATE UNIQUE INDEX IF NOT EXISTS bookings_one_pending ON bookings(pool) WHERE status = 'pending';
