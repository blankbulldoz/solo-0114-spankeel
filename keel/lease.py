import time
from uuid import uuid4

from .errors import Rejected
from .geometry import gaps
from .placement import carve, choose
from . import extent_store


def clock_ms():
    return time.time_ns() // 1_000_000


def reserve(conn, state, payload, now):
    available = gaps(extent_store.live(conn, state['pool']), state['capacity'])
    lo, hi = choose(available, payload['length'], payload['alignment'], state['policy'])
    return [{'grip': uuid4().hex, 'owner': payload['owner'], 'lo': lo, 'hi': hi,
             'deadline': now + payload['hold_seconds'] * 1000, 'alignment': payload['alignment'],
             'phase': 'held'}]


def group(conn, state, payload, now):
    ordered = sorted(({'length': probe['length'], 'alignment': probe['alignment']}
                      for probe in payload['probes']), key=lambda item: (-item['length'], -item['alignment']))
    keep = payload['keep_length']
    preferred = None
    if keep and payload.get('preferred_lo') is not None:
        preferred = (payload['preferred_lo'], payload['preferred_lo'] + keep)
    seated, kept = carve(extent_store.live(conn, state['pool']), state['capacity'], ordered,
                         payload['alignment'], keep=keep, preferred=preferred)
    deadline = now + payload['hold_seconds'] * 1000
    return [{'grip': uuid4().hex, 'owner': payload['owner'], 'lo': lo, 'hi': lo + item['length'],
             'deadline': deadline, 'alignment': item['alignment'], 'phase': 'held'}
            for item, lo in seated], kept


def transition(extent, owner, action, now):
    if extent['owner'] != owner:
        raise Rejected('wrong_owner')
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
