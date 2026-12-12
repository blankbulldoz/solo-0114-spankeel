from psycopg.types.json import Jsonb

from .errors import Rejected


def get(conn, pool, *, lock=False, nowait=False):
    suffix = ' FOR UPDATE NOWAIT' if lock and nowait else ' FOR UPDATE' if lock else ''
    state = conn.execute('SELECT * FROM pools WHERE pool=%s' + suffix, (pool,)).fetchone()
    if state is None:
        raise Rejected('unknown_pool', 404)
    return state


def pools(conn):
    return conn.execute('SELECT * FROM pools ORDER BY pool').fetchall()


def record(conn, pool, action, detail):
    return conn.execute('INSERT INTO operations(pool,action,details) VALUES (%s,%s,%s) '
                        'RETURNING number,occurred', (pool, action, Jsonb(detail))).fetchone()


def history(conn, pool):
    return conn.execute('SELECT number,action,details,occurred FROM operations WHERE pool=%s '
                        'ORDER BY number DESC LIMIT 20', (pool,)).fetchall()
