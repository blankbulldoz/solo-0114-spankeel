from . import booking_store, controls, extent_store, journal
from .db import databases
from .errors import Rejected
from .geometry import gaps
from .identity import digest


def overview(conn, pool, capacity, alignment):
    extents = extent_store.live(conn, pool)
    bookings = booking_store.live(conn, pool)
    available = list(gaps(extent_store.occupied(conn, pool), capacity))
    return {'extents': extents,
            'bookings': bookings,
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


def receipt(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            row = journal.by_request(store, pool, request)
            if not row:
                raise Rejected('unknown_request', 404)
            return row['body']['receipt']


def booking(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            return booking_store.by_request(store, pool, request)
