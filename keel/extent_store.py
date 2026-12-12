from psycopg import sql

from . import booking_store
from .errors import Rejected

FIELDS = ('grip', 'owner', 'lo', 'hi', 'alignment', 'deadline', 'phase')
COLUMNS = sql.SQL(', ').join(map(sql.Identifier, FIELDS))


def live(conn, pool):
    return conn.execute(sql.SQL('SELECT {} FROM extents WHERE pool=%s '
        "AND phase IN ('held','committed') ORDER BY lo,hi,grip").format(COLUMNS), (pool,)).fetchall()


def occupied(conn, pool):
    """Live extents plus tail ranges held by accepted bookings, in address order."""
    rows = [dict(row) for row in live(conn, pool)]
    rows.extend(dict(row, phase='booked') for row in booking_store.live(conn, pool))
    return sorted(rows, key=lambda row: (row['lo'], row['hi']))


def one(conn, pool, grip):
    row = conn.execute(sql.SQL('SELECT {} FROM extents WHERE pool=%s AND grip=%s').format(COLUMNS),
                       (pool, grip)).fetchone()
    if row is None:
        raise Rejected('unknown_grip', 404)
    return row


def elapsed_holds(conn, pool, now, limit):
    query = sql.SQL('SELECT {} FROM extents WHERE pool=%s AND deadline<=%s '
                    "AND phase='held' ORDER BY deadline,grip LIMIT %s").format(COLUMNS)
    return conn.execute(query, (pool, now, limit)).fetchall()


def apply(conn, pool, changes):
    for change in changes:
        if 'booking_id' in change:
            booking_store.apply(conn, pool, change)
            continue
        conn.execute('INSERT INTO extents(pool,grip,owner,lo,hi,alignment,deadline,phase) '
                     'VALUES (%s,%s,%s,%s,%s,%s,%s,%s) '
                     'ON CONFLICT (pool,grip) DO UPDATE SET phase=EXCLUDED.phase, '
                     'owner=EXCLUDED.owner,lo=EXCLUDED.lo,hi=EXCLUDED.hi,'
                     'alignment=EXCLUDED.alignment,deadline=EXCLUDED.deadline',
                     (pool, *(change[key] for key in FIELDS)))
