import time
from uuid import uuid4

from .errors import Rejected
from .geometry import gaps, guarded_clip
from .placement import choose
from . import clearance_store, extent_store


def clock_ms():
    return time.time_ns() // 1_000_000


def reserve(conn, state, payload, now):
    windows = clearance_store.active(conn, state['pool'], now)
    available = guarded_clip(gaps(extent_store.live(conn, state['pool']), state['capacity']), windows)
    lo, hi = choose(list(available), payload['length'], payload['alignment'], state['policy'])
    return [{'grip': uuid4().hex, 'owner': payload['owner'], 'lo': lo, 'hi': hi,
             'deadline': now + payload['hold_seconds'] * 1000, 'alignment': payload['alignment'],
             'phase': 'held'}]


def transition(extent, owner, action, now):
    if extent['owner'] != owner:
        raise Rejected('wrong_owner')
    if extent['phase'] == 'maintenance':
        if action != 'release':
            raise Rejected('invalid_phase', phase=extent['phase'])
        return {**extent, 'phase': 'released'}
    if action == 'confirm':
        if extent['phase'] != 'held':
            raise Rejected('invalid_phase', phase=extent['phase'])
        if extent['deadline'] <= now:
            raise Rejected('hold_elapsed')
        return {**extent, 'phase': 'committed'}
    required = 'held' if action == 'cancel' else 'committed'
    if extent['phase'] != required:
        raise Rejected('invalid_phase', phase=extent['phase'])
    return {**extent, 'phase': 'released'}


def expire(conn, pool, limit, now):
    return [{**row, 'phase': 'expired'} for row in extent_store.elapsed_holds(conn, pool, now, limit)]
