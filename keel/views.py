from . import controls, extent_store, journal, maintenance
from .db import databases
from .errors import Rejected
from .geometry import gaps, subtract
from .identity import digest


def overview(conn, pool, capacity, alignment):
    extents = extent_store.live(conn, pool)
    blocked = maintenance.isolated(conn, pool)
    available = list(subtract(gaps(extents, capacity), blocked))
    return {'extents': extents,
            'isolated': [{'lo': gap.lo, 'hi': gap.hi} for gap in blocked],
            'gaps': [{'lo': gap.lo, 'hi': gap.hi, 'aligned_room': gap.room(alignment)} for gap in available],
            'free': sum(gap.length for gap in available),
            'largest_aligned': max((gap.room(alignment) for gap in available), default=0),
            'extent_digest': digest(extents)}


def layout(pool, alignment):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active'], snapshot=True) as store:
            head = journal.tip(store, pool)
            return {**state, 'alignment': alignment, 'sequence': head['sequence'],
                    **overview(store, pool, state['capacity'], alignment)}


def isolation(pool):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active'], snapshot=True) as store:
            head = journal.tip(store, pool)
            fault_rows = maintenance.faults(store, pool)
            release_rows = maintenance.releases(store, pool)
            tickets, withheld = maintenance.status(fault_rows, release_rows)
            return {'pool': pool, 'site': state['active'], 'sequence': head['sequence'],
                    'held': withheld, 'faults': tickets, 'releases': release_rows}


def receipt(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            row = journal.by_request(store, pool, request)
            if not row:
                raise Rejected('unknown_request', 404)
            return row['body']['receipt']
