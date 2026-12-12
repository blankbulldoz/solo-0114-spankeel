"""Persistent proof that the migrated boundaries are real native integer ranges.

Runs read-only semantic checks on both stations plus two rolled-back DML probes
against the partial GiST EXCLUDE constraint, and writes
``evidence/migration/range-semantics.json``.  Nothing is committed by the probes:
each probe runs in a transaction that is rolled back.

Usage: python -m keel.range_evidence
"""

from __future__ import annotations

import json
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from .config import SITES, dsn

EVIDENCE = Path(__file__).resolve().parents[1] / 'evidence' / 'migration'


def check_site(site: str) -> dict:
    result: dict = {'site': site}
    with psycopg.connect(dsn(site), row_factory=dict_row) as conn:
        result['span_type'] = conn.execute(
            "SELECT format_type(a.atttypid,a.atttypmod) AS t FROM pg_attribute a "
            "JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname='public' AND c.relname='extents' AND a.attname='span'").fetchone()['t']
        result['parity'] = dict(conn.execute(
            "SELECT count(*) AS total, count(span) AS ranged, "
            "count(*) FILTER (WHERE span=int4range(lo::int,hi::int,'[)')) AS parity_ok "
            "FROM extents").fetchone())
        result['landmarks'] = [dict(r) for r in conn.execute(
            """
            SELECT pool, grip, lo, hi, phase, span::text AS span
              FROM extents
             WHERE pool='shelf'
               AND ((lo=0 AND hi=33) OR (lo=64 AND hi=128)
                 OR (lo=128 AND hi=160) OR (lo=160 AND hi=192)
                 OR (lo=33 AND hi=64) OR (lo=33 AND hi=43) OR (lo=48 AND hi=64))
             ORDER BY lo, hi, phase
            """).fetchall()]
        # Native range-operator semantics for the canonical geometry.
        result['hole_touches_walls'] = [dict(r) for r in conn.execute(
            """
            SELECT e.lo AS wall_lo, e.hi AS wall_hi, e.phase,
                   (int4range(33,64,'[)') && e.span) AS overlaps_hole,
                   (int4range(33,64,'[)') -|- e.span) AS adjacent_to_hole
              FROM extents e
             WHERE e.pool='shelf' AND ((e.lo=0 AND e.hi=33) OR (e.lo=64 AND e.hi=128))
             ORDER BY e.lo
            """).fetchall()]
        result['adjacent_pair'] = dict(conn.execute(
            """
            SELECT a.span::text AS left_span, b.span::text AS right_span,
                   (a.span && b.span) AS overlap,
                   (a.span -|- b.span) AS adjacent,
                   (a.span <@ int4range(128,192,'[)')) AS left_in_block,
                   (b.span <@ int4range(128,192,'[)')) AS right_in_block
              FROM extents a JOIN extents b ON a.pool=b.pool
             WHERE a.pool='shelf' AND a.lo=128 AND a.hi=160
               AND b.lo=160 AND b.hi=192
             LIMIT 1
            """).fetchone())
        result['gist_indexes'] = [r['indexname'] for r in conn.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename='extents' AND indexdef ILIKE '%gist%'")]

        # Probe 1: an overlapping LIVE insert must be rejected by the EXCLUDE.
        probe_overlap = {'attempted': '[10,20) held inside live [0,33)'}
        try:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO extents(pool,grip,owner,lo,hi,alignment,deadline,phase) "
                    "VALUES ('shelf','r006-evidence-overlap','evidence',10,20,1,9999999999999,'held')")
            probe_overlap['rejected'] = False
        except psycopg.errors.ExclusionViolation as exc:
            probe_overlap['rejected'] = True
            probe_overlap['sqlstate'] = exc.sqlstate
            probe_overlap['constraint'] = exc.diag.constraint_name
        except Exception as exc:  # noqa: BLE001
            probe_overlap['rejected'] = False
            probe_overlap['unexpected'] = f'{type(exc).__name__}: {exc}'
        finally:
            conn.rollback()
        result['overlap_probe'] = probe_overlap

        # Probe 2: an endpoint-adjacent live insert [33,64) is allowed; the
        # implicit transaction is rolled back in finally so the volume is untouched.
        probe_adjacent = {'attempted': '[33,64) held adjacent to live [0,33) and [64,128)'}
        try:
            conn.execute(
                "INSERT INTO extents(pool,grip,owner,lo,hi,alignment,deadline,phase) "
                "VALUES ('shelf','r006-evidence-adjacent','evidence',33,64,1,9999999999999,'held')")
            probe_adjacent['accepted'] = True
        except Exception as exc:  # noqa: BLE001
            probe_adjacent['accepted'] = False
            probe_adjacent['error'] = f'{type(exc).__name__}: {exc}'
        finally:
            conn.rollback()
        result['adjacent_probe'] = probe_adjacent

    assertions = {
        'span_type_int4range': result['span_type'] == 'int4range',
        'all_rows_ranged_parity': result['parity']['total'] == result['parity']['parity_ok']
        and result['parity']['ranged'] == result['parity']['total'],
        'hole_does_not_overlap_walls': all(r['overlaps_hole'] is False for r in result['hole_touches_walls'])
        and len(result['hole_touches_walls']) == 2,
        'hole_is_adjacent_to_both_walls': all(r['adjacent_to_hole'] is True for r in result['hole_touches_walls']),
        'pair_disjoint_and_adjacent': result['adjacent_pair'].get('overlap') is False
        and result['adjacent_pair'].get('adjacent') is True,
        'gist_exclusion_index_present': bool(result['gist_indexes']),
        'overlapping_live_insert_rejected': probe_overlap.get('rejected') is True
        and probe_overlap.get('constraint') == 'extents_live_no_overlap_excl',
        'adjacent_insert_accepted_then_rolled_back': probe_adjacent.get('accepted') is True,
    }
    result['assertions'] = assertions
    result['all_pass'] = all(assertions.values())
    return result


def main() -> int:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    sites = [check_site(site) for site in SITES]
    report = {'generated_ns': __import__('time').time_ns(), 'sites': sites,
              'all_sites_pass': all(s['all_pass'] for s in sites)}
    (EVIDENCE / 'range-semantics.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str) + '\n')
    print(json.dumps({'all_sites_pass': report['all_sites_pass'],
                      'sites': {s['site']: s['all_pass'] for s in sites}}, ensure_ascii=False))
    return 0 if report['all_sites_pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
