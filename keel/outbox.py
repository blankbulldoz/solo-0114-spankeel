from .db import databases
from .identity import pack


def pending(site, pools, limit=32):
    with databases.connection(site) as conn:
        return conn.execute('SELECT pool,sequence,body FROM journal WHERE NOT sent AND pool=ANY(%s) '
                            'ORDER BY sequence,pool LIMIT %s', (pools, limit)).fetchall()


def publish(bus, stream, site, pools):
    rows = pending(site, pools)
    if not rows:
        return
    with bus.pipeline(transaction=False) as batch:
        for row in rows:
            batch.xadd(stream, {'event': pack(row['body'])})
        batch.execute()
    with databases.connection(site) as conn:
        with conn.cursor() as cursor:
            cursor.executemany('UPDATE journal SET sent=true WHERE pool=%s AND sequence=%s',
                               [(row['pool'], row['sequence']) for row in rows])
