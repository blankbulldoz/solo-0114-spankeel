from . import controls, journal
from .comparison import compare
from .config import SITES
from .db import databases


def desk():
    with databases.connection('control') as conn:
        return [{**state, **compare(state), 'operations': controls.history(conn, state['pool'])}
                for state in controls.pools(conn)]


def events(pool, site, after, limit):
    with databases.connection('control') as control:
        controls.get(control, pool)
    with databases.connection(site, snapshot=True) as store:
        tip = journal.tip(store, pool)
        return {'pool': pool, 'site': site, 'through': tip['sequence'],
                'events': journal.from_sequence(store, pool, after, limit)}
