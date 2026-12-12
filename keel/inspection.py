from . import clearance_store, controls, journal, lease
from .comparison import compare
from .db import databases


def desk():
    now = lease.clock_ms()
    with databases.connection('control') as conn:
        states = controls.pools(conn)
        result = []
        for state in states:
            with databases.connection(state['active'], snapshot=True) as store:
                windows = [dict(row) for row in clearance_store.active(store, state['pool'], now)]
            result.append({**state, **compare(state), 'clearances': windows,
                           'operations': controls.history(conn, state['pool'])})
        return result


def events(pool, site, after, limit):
    with databases.connection('control') as control:
        controls.get(control, pool)
    with databases.connection(site, snapshot=True) as store:
        tip = journal.tip(store, pool)
        return {'pool': pool, 'site': site, 'through': tip['sequence'],
                'events': journal.from_sequence(store, pool, after, limit)}
