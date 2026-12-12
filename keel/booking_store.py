from psycopg import sql

from .errors import Rejected

FIELDS = ('booking_id', 'request', 'owner', 'lo', 'hi', 'alignment', 'deadline', 'phase', 'grip')
COLUMNS = sql.SQL(', ').join(map(sql.Identifier, FIELDS))


def live(conn, pool):
    return conn.execute('SELECT booking_id,request,owner,lo,hi,alignment,deadline,phase,grip '
                        "FROM bookings WHERE pool=%s AND phase='booked' ORDER BY lo,hi,booking_id",
                        (pool,)).fetchall()


def by_request(conn, pool, request):
    row = conn.execute('SELECT booking_id,request,owner,lo,hi,alignment,deadline,phase,grip '
                       'FROM bookings WHERE pool=%s AND request=%s', (pool, request)).fetchone()
    if row is None:
        raise Rejected('unknown_booking', 404)
    return row


def request_taken(conn, pool, request):
    return conn.execute('SELECT 1 FROM bookings WHERE pool=%s AND request=%s',
                        (pool, request)).fetchone() is not None


def elapsed(conn, pool, now, limit):
    return conn.execute('SELECT booking_id,request,owner,lo,hi,alignment,deadline,phase,grip '
                        "FROM bookings WHERE pool=%s AND deadline<=%s AND phase='booked' "
                        'ORDER BY deadline,booking_id LIMIT %s', (pool, now, limit)).fetchall()


def apply(conn, pool, change):
    conn.execute('INSERT INTO bookings(pool,booking_id,request,owner,lo,hi,alignment,deadline,phase,grip) '
                 'VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) '
                 'ON CONFLICT (pool,booking_id) DO UPDATE SET phase=EXCLUDED.phase, grip=EXCLUDED.grip',
                 (pool, *(change[key] for key in FIELDS)))
