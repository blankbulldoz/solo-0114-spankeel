from . import clearance_store, controls, extent_store, journal, lease
from .db import databases
from .errors import Rejected
from .geometry import gaps, guarded_clip
from .identity import digest


def overview(conn, pool, capacity, alignment, windows):
    extents = extent_store.live(conn, pool)
    available = list(guarded_clip(gaps(extents, capacity), windows))
    return {'extents': extents,
            'gaps': [{'lo': gap.lo, 'hi': gap.hi, 'aligned_room': gap.room(alignment)} for gap in available],
            'free': sum(gap.length for gap in available),
            'largest_aligned': max((gap.room(alignment) for gap in available), default=0),
            'extent_digest': digest(extents)}


def layout(pool, alignment):
    now = lease.clock_ms()
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active'], snapshot=True) as store:
            head = journal.tip(store, pool)
            windows = [dict(row) for row in clearance_store.active(store, pool, now)]
            return {**state, 'alignment': alignment, 'sequence': head['sequence'],
                    'clearances': windows, **overview(store, pool, state['capacity'], alignment, windows)}


def receipt(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            row = journal.by_request(store, pool, request)
            if not row:
                raise Rejected('unknown_request', 404)
            return row['body']['receipt']


def clearance(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            return clearance_store.describe(clearance_store.row(store, pool, request))
