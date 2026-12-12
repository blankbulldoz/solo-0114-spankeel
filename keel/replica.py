from . import clearance_store, extent_store, journal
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
        receipt = event['receipt']
        if 'clearance' in receipt:
            clearance_store.save(conn, pool, receipt['clearance'])
        for record in receipt.get('clearance_updates', []):
            clearance_store.save(conn, pool, record)
        extent_store.apply(conn, pool, receipt['changes'])
        journal.append(conn, event, replica=True)
