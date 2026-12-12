from psycopg.types.json import Jsonb

from .identity import digest


def tip(conn, pool, *, lock=False):
    suffix = ' FOR UPDATE' if lock else ''
    return conn.execute('SELECT * FROM tips WHERE pool=%s' + suffix, (pool,)).fetchone()


def by_request(conn, pool, request):
    return conn.execute('SELECT body, fingerprint FROM journal WHERE pool=%s AND request=%s',
                        (pool, request)).fetchone()


def event_at(conn, pool, sequence):
    row = conn.execute('SELECT body FROM journal WHERE pool=%s AND sequence=%s', (pool, sequence)).fetchone()
    return row['body'] if row else None


def make(state, previous, request, fingerprint, action, changes, now, extra=None, receipt_extra=None):
    sequence = previous['sequence'] + 1
    receipt = {'request': request, 'sequence': sequence, 'epoch': state['epoch'],
               'site': state['active'], 'policy_revision': state['settings_revision'],
               'action': action, 'changes': changes, 'accepted_ms': now}
    if receipt_extra:
        receipt = {**receipt, **receipt_extra}
    body = {'pool': state['pool'], 'origin': state['active'], 'receipt': receipt,
            'fingerprint': fingerprint, 'parent': previous['digest']}
    if extra:
        body = {**extra, **body}
    return {**body, 'digest': digest(body)}


def append(conn, event, *, replica):
    receipt = event['receipt']
    conn.execute('INSERT INTO journal(pool,sequence,request,fingerprint,digest,body,origin,sent) '
                 'VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
                 (event['pool'], receipt['sequence'], receipt['request'], event['fingerprint'],
                  event['digest'], Jsonb(event), event['origin'], replica))
    conn.execute('UPDATE tips SET sequence=%s,digest=%s WHERE pool=%s',
                 (receipt['sequence'], event['digest'], event['pool']))


def from_sequence(conn, pool, after, limit):
    return [row['body'] for row in conn.execute('SELECT body FROM journal WHERE pool=%s AND sequence>%s '
                            'ORDER BY sequence LIMIT %s', (pool, after, limit)).fetchall()]
