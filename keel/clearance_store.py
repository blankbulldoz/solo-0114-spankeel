from psycopg.types.json import Jsonb

from .errors import Rejected

FIELDS = ('request', 'lo', 'hi', 'start_ms', 'end_ms', 'status', 'result',
          'blocking', 'vacated', 'sequence')


def row(conn, pool, request, *, lock=False):
    suffix = ' FOR UPDATE' if lock else ''
    data = conn.execute(
        f'SELECT {", ".join(FIELDS)} FROM clearances WHERE pool=%s AND request=%s{suffix}',
        (pool, request)).fetchone()
    if data is None:
        raise Rejected('unknown_clearance', 404, request=request)
    return data


def active(conn, pool, now):
    """Registered windows that still block ordinary placement at ``now``."""
    return conn.execute(
        "SELECT request, lo, hi, start_ms, end_ms, status, result, blocking, vacated, sequence "
        "FROM clearances "
        "WHERE pool=%s AND status='open' AND start_ms<=%s AND end_ms>%s ORDER BY lo, request",
        (pool, now, now)).fetchall()


def open_overlap(conn, pool, lo, hi):
    return conn.execute(
        "SELECT request, lo, hi FROM clearances WHERE pool=%s AND status='open' "
        "AND lo<%s AND hi>%s ORDER BY lo, request", (pool, hi, lo)).fetchall()


def save(conn, pool, record):
    conn.execute(
        'INSERT INTO clearances(pool, request, lo, hi, start_ms, end_ms, status, result, '
        'blocking, vacated, sequence) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) '
        'ON CONFLICT (pool, request) DO UPDATE SET status=EXCLUDED.status, result=EXCLUDED.result, '
        'blocking=EXCLUDED.blocking, vacated=EXCLUDED.vacated, sequence=EXCLUDED.sequence',
        (pool, record['request'], record['lo'], record['hi'], record['start_ms'], record['end_ms'],
         record['status'], record['result'], Jsonb(record['blocking']), Jsonb(record['vacated']),
         record['sequence']))


def merge_range(pieces, lo, hi):
    """Union a half-open range into a sorted list of disjoint ranges."""
    merged = []
    for existing in [*pieces, (lo, hi)]:
        cur_lo, cur_hi = existing
        if merged and cur_lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], cur_hi))
        else:
            merged.append((cur_lo, cur_hi))
    return merged


def describe(record):
    return {key: record[key] for key in FIELDS if key not in ('blocking', 'vacated')} | {
        'blocking': list(record['blocking']), 'vacated': [list(piece) for piece in record['vacated']]}
