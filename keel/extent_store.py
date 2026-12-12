from psycopg import sql

from .errors import Rejected

FIELDS = ('grip', 'owner', 'lo', 'hi', 'alignment', 'deadline', 'phase')
COLUMNS = sql.SQL(', ').join(map(sql.Identifier, FIELDS))

# The native-range migration (keel.migration) adds a stored ``span int4range``
# column to extents.  Once it exists, live reads derive the HTTP boundary fields
# from lower(span)/upper(span) -- the allocation model then literally reads the
# native integer interval.  The returned row shape is unchanged, so the HTTP
# contract and the journal receipts keep using ``lo``/``hi`` half-open bounds.
SPAN_READY_ATTR = '_sk_span_ready'


def span_ready(conn) -> bool:
    cached = getattr(conn, SPAN_READY_ATTR, None)
    if cached is not None:
        return cached
    row = conn.execute(
        """
        SELECT 1 FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'extents'
          AND a.attname = 'span' AND NOT a.attisdropped
        """
    ).fetchone()
    ready = row is not None
    try:
        setattr(conn, SPAN_READY_ATTR, ready)
    except (AttributeError, TypeError):
        pass
    return ready


def live(conn, pool):
    if span_ready(conn):
        return conn.execute(
            """
            SELECT grip, owner, lower(span) AS lo, upper(span) AS hi,
                   alignment, deadline, phase
              FROM extents
             WHERE pool=%s AND phase IN ('held','committed')
             ORDER BY lower(span), upper(span), grip
            """,
            (pool,),
        ).fetchall()
    return conn.execute(sql.SQL('SELECT {} FROM extents WHERE pool=%s '
                                "AND phase IN ('held','committed') ORDER BY lo,hi,grip").format(COLUMNS),
                        (pool,)).fetchall()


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
        conn.execute('INSERT INTO extents(pool,grip,owner,lo,hi,alignment,deadline,phase) '
                     'VALUES (%s,%s,%s,%s,%s,%s,%s,%s) '
                     'ON CONFLICT (pool,grip) DO UPDATE SET phase=EXCLUDED.phase',
                     (pool, *(change[key] for key in FIELDS)))
