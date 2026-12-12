from psycopg import sql

from .errors import Rejected

FIELDS = ('grip', 'owner', 'lo', 'hi', 'alignment', 'deadline', 'return_by', 'work_token',
          'confirmed_late', 'phase')
COLUMNS = sql.SQL(', ').join(map(sql.Identifier, FIELDS))


def live(conn, pool):
    return conn.execute(sql.SQL('SELECT {} FROM extents WHERE pool=%s '
        "AND phase IN ('held','committed') ORDER BY lo,hi,grip").format(COLUMNS), (pool,)).fetchall()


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
        conn.execute('INSERT INTO extents(pool,grip,owner,lo,hi,alignment,deadline,return_by,work_token,'
                     'confirmed_late,phase) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) '
                     'ON CONFLICT (pool,grip) DO UPDATE SET phase=EXCLUDED.phase, '
                     'confirmed_late=EXCLUDED.confirmed_late',
                     (pool, *(change[key] for key in FIELDS)))
