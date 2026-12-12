-- 尺隙 Spankeel · 区段边界原生整数区间迁移（v1，幂等，可重复执行）
--
-- 目标：把 extents.lo / extents.hi 两个 BIGINT 边界逐步迁成 PostgreSQL 原生
-- int4range 半开区间 span = int4range(lo, hi, '[)')。
--
-- 设计要点（与 keel/migrate.py 保持一致，Python 迁移器还会写 migration_runs 台账）：
--   1. 只新增 span 并回填历史行；lo/hi 与 HTTP 契约 {lo,hi} 在整个滚动升级期间不变。
--   2. BEFORE INSERT/UPDATE 触发器保证任何旧版本写入（只给 lo/hi）也能维护 span。
--   3. 回填后加 NOT NULL、边界一致性 CHECK，以及仅对活动区段（held/committed）生效的
--      部分 GiST 排他约束，用原生区间运算符 && 强制执行“同池活动区段不得相交”。
--   4. 已归还(released)/已过期(expired) 的历史标识允许地址复用，因此不进排他谓词。
--   5. 本脚本不触碰 journal / tips / 回执链；重复执行不重写任何既有回执。
--
-- 用法（在每个站点的存储库上分别执行）：
--   psql "$KEEL_FLINT" -v ON_ERROR_STOP=1 -f sql/migration_range.sql
--   psql "$KEEL_MICA"  -v ON_ERROR_STOP=1 -f sql/migration_range.sql

CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS migration_state (
    key   TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS migration_runs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    site TEXT NOT NULL,
    stage TEXT NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running',
    detail JSONB NOT NULL DEFAULT '{}'::jsonb
);

-- Stage add: 原生区间列 + 历史回填（只回填 NULL，重复运行零重写）。
ALTER TABLE extents ADD COLUMN IF NOT EXISTS span int4range;

UPDATE extents
   SET span = int4range(lo::integer, hi::integer, '[)')
 WHERE span IS NULL;

CREATE OR REPLACE FUNCTION extents_span_sync() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.span := int4range(NEW.lo::integer, NEW.hi::integer, '[)');
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS extents_span_sync ON extents;
CREATE TRIGGER extents_span_sync
    BEFORE INSERT OR UPDATE ON extents
    FOR EACH ROW EXECUTE FUNCTION extents_span_sync();

-- Stage enforce: 非空与半开边界一致性。
ALTER TABLE extents ALTER COLUMN span SET NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'extents_span_parity_check') THEN
        ALTER TABLE extents
            ADD CONSTRAINT extents_span_parity_check
            CHECK (lower(span) = lo::integer
                   AND upper(span) = hi::integer
                   AND lower_inc(span)
                   AND NOT upper_inc(span));
    END IF;
END $$;

-- 原生区间排他：同一池内活动区段的 span 不得相交（端点相接 [a,b)+[b,c) 不算相交）。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'extents_live_no_overlap_excl') THEN
        ALTER TABLE extents
            ADD CONSTRAINT extents_live_no_overlap_excl
            EXCLUDE USING gist (pool WITH =, span WITH &&)
            WHERE (phase IN ('held', 'committed'));
    END IF;
END $$;

INSERT INTO migration_state(key, value) VALUES
    ('range_type', to_jsonb('int4range'::text)),
    ('bounds', to_jsonb('[)'::text)),
    ('range_enforced', to_jsonb(true)),
    ('migrated_at', to_jsonb(clock_timestamp()))
ON CONFLICT (key) DO UPDATE
   SET value = EXCLUDED.value, updated_at = clock_timestamp();
