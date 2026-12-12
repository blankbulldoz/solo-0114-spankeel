from . import bookings, controls, journal
from .comparison import compare
from .db import databases


def desk():
    result = []
    for state in control_states():
        with databases.connection('control') as conn:
            row = bookings.visible(conn, state['pool'])
            history = controls.history(conn, state['pool'])
        result.append({**state, **compare(state), 'operations': history,
                       'booking': bookings.public(row) if row else None})
    return result


def control_states():
    bookings.attempt_all()
    with databases.connection('control') as conn:
        return controls.pools(conn)


def events(pool, site, after, limit):
    with databases.connection('control') as control:
        controls.get(control, pool)
    with databases.connection(site, snapshot=True) as store:
        tip = journal.tip(store, pool)
        return {'pool': pool, 'site': site, 'through': tip['sequence'],
                'events': journal.from_sequence(store, pool, after, limit)}
