from .errors import Rejected
from .geometry import Gap


def faults(conn, pool):
    return conn.execute('SELECT fault,lo,hi,recorded_ms FROM faults WHERE pool=%s '
                        'ORDER BY recorded_ms,fault', (pool,)).fetchall()


def releases(conn, pool):
    return conn.execute('SELECT fault,retest,lo,hi,collected_ms FROM fault_releases WHERE pool=%s '
                        'ORDER BY retest,fault,lo', (pool,)).fetchall()


def subtract_pairs(spans, cuts):
    remaining = []
    for lo, hi in spans:
        cursor = lo
        for cut_lo, cut_hi in sorted(cuts):
            if cut_hi <= cursor:
                continue
            if cut_lo >= hi:
                break
            if cut_lo > cursor:
                remaining.append((cursor, min(cut_lo, hi)))
            cursor = max(cursor, cut_hi)
            if cursor >= hi:
                break
        if cursor < hi:
            remaining.append((cursor, hi))
    return remaining


def union_pairs(spans):
    merged = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def held_spans(ticket, cuts):
    return subtract_pairs([(ticket['lo'], ticket['hi'])], cuts)


def grouped(release_rows):
    cuts = {}
    for row in release_rows:
        cuts.setdefault(row['fault'], []).append((row['lo'], row['hi']))
    return cuts


def isolated(conn, pool):
    tickets = faults(conn, pool)
    if not tickets:
        return []
    cuts = grouped(releases(conn, pool))
    held = []
    for ticket in tickets:
        held.extend(held_spans(ticket, cuts.get(ticket['fault'], [])))
    return [Gap(lo, hi) for lo, hi in union_pairs(held)]


def report(state, request, payload):
    if payload['hi'] > state['capacity']:
        raise Rejected('outside_pool', 422)
    fault = {'fault': request, 'lo': payload['lo'], 'hi': payload['hi'],
             'recorded_ms': payload['recorded_ms']}
    return {'faults': [fault], 'releases': []}


def retest(conn, state, request, payload):
    if payload['hi'] > state['capacity']:
        raise Rejected('outside_pool', 422)
    pool = state['pool']
    cuts = grouped(releases(conn, pool))
    planned = []
    for ticket in faults(conn, pool):
        if ticket['recorded_ms'] > payload['collected_ms']:
            continue
        for lo, hi in held_spans(ticket, cuts.get(ticket['fault'], [])):
            lo, hi = max(lo, payload['lo']), min(hi, payload['hi'])
            if lo < hi:
                planned.append({'fault': ticket['fault'], 'retest': request, 'lo': lo, 'hi': hi,
                                'collected_ms': payload['collected_ms']})
    return {'faults': [], 'releases': planned}


def apply(conn, pool, changes):
    if not changes:
        return
    for fault in changes.get('faults', []):
        conn.execute('INSERT INTO faults(pool,fault,lo,hi,recorded_ms) VALUES (%s,%s,%s,%s,%s) '
                     'ON CONFLICT (pool,fault) DO NOTHING',
                     (pool, fault['fault'], fault['lo'], fault['hi'], fault['recorded_ms']))
    for release in changes.get('releases', []):
        conn.execute('INSERT INTO fault_releases(pool,fault,retest,lo,hi,collected_ms) '
                     'VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                     (pool, release['fault'], release['retest'], release['lo'], release['hi'],
                      release['collected_ms']))


def status(fault_rows, release_rows):
    cuts = grouped(release_rows)
    credited = {}
    for row in release_rows:
        credited.setdefault(row['fault'], []).append(row)
    tickets, segments = [], []
    for row in fault_rows:
        held = held_spans(row, cuts.get(row['fault'], []))
        tickets.append({'fault': row['fault'], 'lo': row['lo'], 'hi': row['hi'],
                        'recorded_ms': row['recorded_ms'],
                        'held': [{'lo': lo, 'hi': hi} for lo, hi in held],
                        'released': [{'retest': r['retest'], 'lo': r['lo'], 'hi': r['hi'],
                                      'collected_ms': r['collected_ms']}
                                     for r in sorted(credited.get(row['fault'], []),
                                                     key=lambda r: (r['retest'], r['lo']))]})
        segments.extend((lo, hi, row['fault']) for lo, hi in held)
    points = sorted({point for lo, hi, _ in segments for point in (lo, hi)})
    withheld = []
    for lo, hi in zip(points, points[1:]):
        holders = sorted({fault for span_lo, span_hi, fault in segments
                          if span_lo <= lo and span_hi >= hi})
        if holders:
            withheld.append({'lo': lo, 'hi': hi, 'faults': holders})
    return tickets, withheld
