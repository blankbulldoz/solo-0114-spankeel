"""Gradual migration of the ``extents`` boundaries to a native integer range.

The storage contract of Spankeel stays exactly ``{lo, hi}`` half-open integer
boundaries on the HTTP and journal-event sides.  This module migrates one
station's independent PostgreSQL storage database to also carry a native
``int4range`` column ``span = int4range(lo, hi, '[)')``:

* stage ``add``     -- add ``span``, backfill historical rows, keep it in sync
                       with a BEFORE trigger so an un-migrated peer (old code
                       writing only ``lo/hi``) keeps working;
* stage ``enforce`` -- NOT NULL, parity CHECK and a partial GiST EXCLUDE
                       constraint using the native ``&&`` overlap operator for
                       live (``held``/``committed``) extents only;
* stage ``cutover`` -- record that reads may derive boundaries from
                       ``lower(span)/upper(span)`` (``extent_store`` does this
                       automatically once the column exists).

The migration is idempotent.  Re-running it never UPDATEs already migrated
rows and never touches the ``journal`` receipt chain.

CLI::

    python -m keel.migrate --site mica
    python -m keel.migrate --site all --evidence-dir evidence/migration
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from .config import SITES, dsn

RANGE_TYPE = 'int4range'
PARITY_CONSTRAINT = 'extents_span_parity_check'
OVERLAP_CONSTRAINT = 'extents_live_no_overlap_excl'
TRIGGER_NAME = 'extents_span_sync'
FUNCTION_NAME = 'extents_span_sync'


def connect(site: str):
    return psycopg.connect(dsn(site), row_factory=dict_row)


def _column_exists(conn, table: str, column: str) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = %s
          AND a.attname = %s AND NOT a.attisdropped
        """,
        (table, column),
    ).fetchone()
    return row is not None


def _constraint_exists(conn, name: str) -> bool:
    return conn.execute('SELECT 1 FROM pg_constraint WHERE conname=%s', (name,)).fetchone() is not None


def _record_start(conn, site: str, stage: str) -> int:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS migration_runs (
            id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            site TEXT NOT NULL,
            stage TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            finished_at TIMESTAMPTZ,
            status TEXT NOT NULL DEFAULT 'running',
            detail JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    row = conn.execute(
        'INSERT INTO migration_runs(site, stage) VALUES (%s, %s) RETURNING id',
        (site, stage),
    ).fetchone()
    conn.commit()
    return row['id']


def _record_finish(conn, run_id: int, status: str, detail: dict[str, Any]) -> None:
    conn.execute(
        'UPDATE migration_runs SET finished_at=clock_timestamp(), status=%s, detail=%s WHERE id=%s',
        (status, psycopg.types.json.Jsonb(detail), run_id),
    )
    conn.commit()


def migrate_site(site: str, *, stages: tuple[str, ...] = ('add', 'enforce', 'cutover')) -> dict[str, Any]:
    if site not in SITES:
        raise ValueError(f'unknown site: {site}')
    report: dict[str, Any] = {'site': site, 'stages': [], 'started_ns': time.time_ns()}
    with connect(site) as conn:
        run_id = _record_start(conn, site, '+'.join(stages))
        try:
            conn.execute('CREATE EXTENSION IF NOT EXISTS btree_gist')
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS migration_state (
                    key TEXT PRIMARY KEY,
                    value JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                )
                """
            )
            conn.commit()

            if 'add' in stages:
                step: dict[str, Any] = {'stage': 'add'}
                existed = _column_exists(conn, 'extents', 'span')
                step['span_column_existed'] = existed
                if not existed:
                    conn.execute(f'ALTER TABLE extents ADD COLUMN span {RANGE_TYPE}')
                    conn.commit()
                # Backfill only rows that still lack the range: a re-run rewrites nothing.
                cur = conn.execute(
                    "UPDATE extents SET span = int4range(lo::integer, hi::integer, '[)') "
                    'WHERE span IS NULL'
                )
                step['rows_backfilled'] = cur.rowcount
                conn.commit()

                conn.execute(
                    f"""
                    CREATE OR REPLACE FUNCTION {FUNCTION_NAME}() RETURNS trigger
                    LANGUAGE plpgsql AS $$
                    BEGIN
                        NEW.span := int4range(NEW.lo::integer, NEW.hi::integer, '[)');
                        RETURN NEW;
                    END;
                    $$
                    """
                )
                conn.execute(f'DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON extents')
                conn.execute(
                    f'CREATE TRIGGER {TRIGGER_NAME} BEFORE INSERT OR UPDATE ON extents '
                    f'FOR EACH ROW EXECUTE FUNCTION {FUNCTION_NAME}()'
                )
                conn.commit()
                step['trigger'] = TRIGGER_NAME
                report['stages'].append(step)

            if 'enforce' in stages:
                step = {'stage': 'enforce'}
                conn.execute(
                    "UPDATE extents SET span = int4range(lo::integer, hi::integer, '[)') "
                    'WHERE span IS NULL'
                )
                conn.execute('ALTER TABLE extents ALTER COLUMN span SET NOT NULL')
                if not _constraint_exists(conn, PARITY_CONSTRAINT):
                    conn.execute(
                        f"""
                        ALTER TABLE extents ADD CONSTRAINT {PARITY_CONSTRAINT}
                        CHECK (lower(span) = lo::integer
                               AND upper(span) = hi::integer
                               AND lower_inc(span) AND NOT upper_inc(span))
                        """
                    )
                    step['parity_constraint_created'] = True
                else:
                    step['parity_constraint_created'] = False
                if not _constraint_exists(conn, OVERLAP_CONSTRAINT):
                    conn.execute(
                        f"""
                        ALTER TABLE extents ADD CONSTRAINT {OVERLAP_CONSTRAINT}
                        EXCLUDE USING gist (pool WITH =, span WITH &&)
                        WHERE (phase IN ('held', 'committed'))
                        """
                    )
                    step['overlap_constraint_created'] = True
                else:
                    step['overlap_constraint_created'] = False
                conn.commit()
                report['stages'].append(step)

            if 'cutover' in stages:
                conn.execute(
                    """
                    INSERT INTO migration_state(key, value) VALUES
                        ('range_type', to_jsonb(%s::text)),
                        ('bounds', to_jsonb('[)'::text)),
                        ('range_enforced', to_jsonb(true)),
                        ('read_cutover', to_jsonb(true)),
                        ('migrated_at', to_jsonb(clock_timestamp()))
                    ON CONFLICT (key) DO UPDATE
                       SET value = EXCLUDED.value, updated_at = clock_timestamp()
                    """,
                    (RANGE_TYPE,),
                )
                conn.commit()
                report['stages'].append({'stage': 'cutover'})

            report['run_id'] = run_id
            report['finished_ns'] = time.time_ns()
            _record_finish(conn, run_id, 'succeeded', report)
            # Re-read after the finish commit so the persisted report shows every
            # ledger row (including this run) as succeeded.
            report['verification'] = verify_site(site)
            return report
        except Exception as exc:  # noqa: BLE001 - record and surface to caller
            _record_finish(conn, run_id, 'failed', {'error': f'{type(exc).__name__}: {exc}'})
            raise


def verify_site(site: str) -> dict[str, Any]:
    """Persistent proof that the historical boundaries are native ranges."""
    with connect(site) as conn:
        type_row = conn.execute(
            """
            SELECT format_type(a.atttypid, a.atttypmod) AS type_name
              FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
             WHERE c.relname='extents' AND a.attname='span' AND NOT a.attisdropped
            """
        ).fetchone()
        stats = conn.execute(
            """
            SELECT count(*) AS total_rows,
                   count(span) AS ranged_rows,
                   count(*) FILTER (WHERE span = int4range(lo::integer, hi::integer, '[)')) AS parity_rows,
                   count(*) FILTER (WHERE phase IN ('held','committed')) AS live_rows
              FROM extents
            """
        ).fetchone()
        overlaps = conn.execute(
            """
            SELECT a.pool, a.grip AS grip_a, b.grip AS grip_b,
                   lower(a.span) AS a_lo, upper(a.span) AS a_hi,
                   lower(b.span) AS b_lo, upper(b.span) AS b_hi
              FROM extents a JOIN extents b
                ON a.pool = b.pool AND a.grip < b.grip
               AND a.phase IN ('held','committed') AND b.phase IN ('held','committed')
               AND a.span && b.span
             ORDER BY a.pool, a.grip, b.grip
            """
        ).fetchall()
        constraints = conn.execute(
            "SELECT conname, contype, pg_get_constraintdef(oid) AS definition "
            "FROM pg_constraint WHERE conrelid='extents'::regclass ORDER BY conname"
        ).fetchall()
        indexes = conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename='extents' ORDER BY indexname"
        ).fetchall()
        runs = conn.execute(
            'SELECT id, stage, started_at, finished_at, status, detail '
            'FROM migration_runs WHERE site=%s ORDER BY id',
            (site,),
        ).fetchall()
        state = conn.execute('SELECT key, value FROM migration_state ORDER BY key').fetchall()
    return {
        'site': site,
        'span_type': type_row['type_name'] if type_row else None,
        **{k: (v if not hasattr(v, 'isoformat') else v.isoformat()) for k, v in stats.items()},
        'overlapping_live_pairs': [dict(r) for r in overlaps],
        'constraints': [{'name': r['conname'], 'type': r['contype'], 'definition': r['definition']}
                        for r in constraints],
        'indexes': [{'name': r['indexname'], 'definition': r['indexdef']} for r in indexes],
        'migration_runs': [
            {'id': r['id'], 'stage': r['stage'], 'status': r['status'],
             'started_at': r['started_at'].isoformat(),
             'finished_at': r['finished_at'].isoformat() if r['finished_at'] else None,
             'detail': r['detail']}
            for r in runs
        ],
        'state': {r['key']: r['value'] for r in state},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Migrate Spankeel extent boundaries to native int4range')
    parser.add_argument('--site', choices=('flint', 'mica', 'all'), default='all')
    parser.add_argument('--evidence-dir', default=None, help='write per-site verification JSON here')
    args = parser.parse_args(argv)
    sites = list(SITES) if args.site == 'all' else [args.site]
    reports = [migrate_site(site) for site in sites]
    if args.evidence_dir:
        out = Path(args.evidence_dir)
        out.mkdir(parents=True, exist_ok=True)
        for report in reports:
            (out / f'migration-{report["site"]}-report.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print(json.dumps({'migrated': [r['site'] for r in reports], 'reports': reports},
                     ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
