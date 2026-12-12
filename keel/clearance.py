from uuid import uuid4

from . import clearance_store, extent_store
from .errors import Rejected


def blocking_grips(conn, pool, lo, hi):
    return [extent['grip'] for extent in extent_store.live(conn, pool)
            if extent['lo'] < hi and extent['hi'] > lo]


def register(conn, state, request_id, payload, now):
    pool = state['pool']
    lo, hi = payload['lo'], payload['hi']
    if hi > state['capacity']:
        raise Rejected('extent_outside_pool', 422)
    overlaps = [window for window in clearance_store.open_overlap(conn, pool, lo, hi)
                if window['request'] != request_id]
    if overlaps:
        raise Rejected('clearance_overlap', conflicts=[dict(row) for row in overlaps])
    record = {'request': request_id, 'lo': lo, 'hi': hi,
              'start_ms': payload['start_ms'], 'end_ms': payload['end_ms'],
              'status': 'open', 'result': None, 'blocking': [], 'vacated': [],
              'sequence': None}
    return {'clearance': record}


def claim(conn, state, payload, now):
    pool = state['pool']
    window = clearance_store.row(conn, pool, payload['clearance'], lock=True)
    if window['status'] != 'open':
        raise Rejected('clearance_closed', result=window['result'])
    if now >= window['end_ms']:
        raise Rejected('clearance_due', end_ms=window['end_ms'])
    blockers = blocking_grips(conn, pool, window['lo'], window['hi'])
    if blockers:
        raise Rejected('clearance_blocked', blocking=blockers,
                       clearance=clearance_store.describe(window))
    # The window itself is excluded from ordinary gaps; claim the exact range
    # once every holder inside it has left.
    return {'extent': {'grip': uuid4().hex, 'owner': payload['owner'],
                       'lo': window['lo'], 'hi': window['hi'],
                       'deadline': 0, 'alignment': 1, 'phase': 'maintenance'},
            'clearance': clearance_store.describe(window)}


def conclude(conn, state, payload, now):
    pool = state['pool']
    window = dict(clearance_store.row(conn, pool, payload['clearance'], lock=True))
    if window['status'] == 'closed':
        return {'clearance': window, 'maintenance': None}
    if now < window['end_ms']:
        raise Rejected('clearance_not_due', end_ms=window['end_ms'], now_ms=now)
    extent = conn.execute(
        "SELECT grip, owner, lo, hi FROM extents WHERE pool=%s AND phase='maintenance' "
        "AND lo=%s AND hi=%s", (pool, window['lo'], window['hi'])).fetchone()
    if extent is not None:
        window['result'], window['blocking'] = 'vacant', []
    else:
        blockers = blocking_grips(conn, pool, window['lo'], window['hi'])
        window['result'] = 'blocked' if blockers else 'vacant'
        window['blocking'] = blockers
    window['status'] = 'closed'
    return {'clearance': window, 'maintenance': dict(extent) if extent else None}
