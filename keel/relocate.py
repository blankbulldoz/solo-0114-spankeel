from hashlib import sha256

from . import extent_store
from .errors import Rejected
from .identity import pack

RELOCATION_ALIGNMENT = 64


def moving_grip(grip):
    """Deterministic handle of the in-transit extent paired with a source grip."""
    return sha256(pack({'relocation_target': grip}).encode()).hexdigest()


def begin(conn, state, payload, now):
    pool = state['pool']
    source = extent_store.one(conn, pool, payload['grip'])
    if source['owner'] != payload['owner']:
        raise Rejected('wrong_owner')
    if source['phase'] != 'committed':
        raise Rejected('invalid_phase', phase=source['phase'])
    target_lo = payload['target']
    if target_lo < 0 or target_lo % RELOCATION_ALIGNMENT:
        raise Rejected('invalid_alignment')
    if extent_store.by_phase(conn, pool, moving_grip(payload['grip']), 'moving') is not None:
        raise Rejected('relocation_active')
    if target_lo == source['lo']:
        raise Rejected('target_occupied')
    target_hi = target_lo + (source['hi'] - source['lo'])
    if target_hi > state['capacity']:
        raise Rejected('no_aligned_extent')
    for extent in extent_store.live(conn, pool):
        if target_lo < extent['hi'] and extent['lo'] < target_hi:
            raise Rejected('target_occupied')
    return [{'grip': moving_grip(payload['grip']), 'owner': source['owner'],
             'lo': target_lo, 'hi': target_hi, 'alignment': RELOCATION_ALIGNMENT,
             'deadline': source['deadline'], 'phase': 'moving'}]


def finish(conn, pool, payload, now):
    source = extent_store.one(conn, pool, payload['grip'])
    if source['owner'] != payload['owner']:
        raise Rejected('wrong_owner')
    moving = extent_store.by_phase(conn, pool, moving_grip(payload['grip']), 'moving')
    if moving is None:
        raise Rejected('no_active_relocation')
    settled = {**source, 'lo': moving['lo'], 'hi': moving['hi'],
               'alignment': moving['alignment'], 'phase': 'committed'}
    return [settled, {**moving, 'phase': 'released'}]


def cancel(conn, pool, payload, now):
    extent_store.one(conn, pool, payload['grip'])
    moving = extent_store.by_phase(conn, pool, moving_grip(payload['grip']), 'moving')
    if moving is None:
        raise Rejected('no_active_relocation')
    return [{**moving, 'phase': 'released'}]
