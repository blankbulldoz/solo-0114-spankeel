from . import extent_store, journal, maintenance
from .config import opposite
from .db import databases
from .identity import digest


def apply(event):
    pool = event['pool']
    sequence = event['receipt']['sequence']
    target = opposite(event['origin'])
    with databases.connection(target) as conn:
        tip = journal.tip(conn, pool, lock=True)
        if digest({key: value for key, value in event.items() if key != 'digest'}) != event['digest']:
            raise ValueError(f'{pool} {sequence}: invalid event digest')
        if sequence <= tip['sequence']:
            prior = journal.event_at(conn, pool, sequence)
            if prior != event:
                raise ValueError(f'{pool} {sequence}: divergent event history')
            conn.execute('UPDATE tips SET replays=replays+1 WHERE pool=%s', (pool,))
            return
        if sequence != tip['sequence'] + 1 or tip['digest'] != event['parent']:
            raise ValueError(f'{pool} {sequence}: missing or divergent predecessor')
        extent_store.apply(conn, pool, event['receipt']['changes'])
        maintenance.apply(conn, pool, event['receipt'].get('maintenance'))
        journal.append(conn, event, replica=True)
