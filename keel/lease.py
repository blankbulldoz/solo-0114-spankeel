import time
from uuid import uuid4

from . import booking_store, extent_store
from .errors import Rejected
from .geometry import gaps
from .placement import choose


def clock_ms():
    return time.time_ns() // 1_000_000


def reserve(conn, state, payload, now):
    available = gaps(extent_store.occupied(conn, state['pool']), state['capacity'])
    lo, hi = choose(available, payload['length'], payload['alignment'], state['policy'])
    return [{'grip': uuid4().hex, 'owner': payload['owner'], 'lo': lo, 'hi': hi,
             'deadline': now + payload['hold_seconds'] * 1000, 'alignment': payload['alignment'],
             'phase': 'held'}]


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


def shorten(conn, state, payload, now):
    pool = state['pool']
    extent = extent_store.one(conn, pool, payload['grip'])
    if extent['owner'] != payload['owner']:
        raise Rejected('wrong_owner')
    if extent['phase'] != 'committed':
        raise Rejected('invalid_phase', phase=extent['phase'])
    keep = payload['keep']
    if keep >= extent['hi'] - extent['lo'] or keep <= 0:
        raise Rejected('invalid_keep_length', current_lo=extent['lo'], current_hi=extent['hi'])
    new_hi = extent['lo'] + keep
    if new_hi <= extent['lo']:
        raise Rejected('invalid_keep_length')
    changes = [{**extent, 'hi': new_hi, 'phase': 'committed'}]
    offer = payload.get('booking')
    if offer:
        if booking_store.request_taken(conn, pool, offer['request']):
            raise Rejected('request_payload_conflict')
        length, alignment = offer['length'], offer['alignment']
        # The promised segment starts at the first aligned cell of the freed tail,
        # so the handshake keeps both sides' start addresses fixed.
        tail_lo = ((new_hi + alignment - 1) // alignment) * alignment
        tail_hi = tail_lo + length
        if tail_lo < new_hi or tail_hi > extent['hi']:
            raise Rejected('booking_outside_tail', tail=[new_hi, extent['hi']])
        changes.append({'booking_id': uuid4().hex, 'request': offer['request'],
                        'owner': offer['owner'], 'lo': tail_lo, 'hi': tail_hi,
                        'alignment': alignment,
                        'deadline': now + offer['hold_seconds'] * 1000,
                        'phase': 'booked', 'grip': None})
    return changes


def claim(conn, state, payload, now):
    booking = booking_store.by_request(conn, state['pool'], payload['booking'])
    if booking['owner'] != payload['owner']:
        raise Rejected('wrong_owner')
    if booking['deadline'] <= now:
        raise Rejected('booking_elapsed')
    if booking['phase'] != 'booked':
        raise Rejected('invalid_phase', phase=booking['phase'])
    grip = uuid4().hex
    held = {'grip': grip, 'owner': booking['owner'], 'lo': booking['lo'], 'hi': booking['hi'],
            'alignment': booking['alignment'], 'deadline': booking['deadline'], 'phase': 'held'}
    settled = {**booking, 'phase': 'claimed', 'grip': grip}
    return [held, settled]


def expire(conn, pool, limit, now):
    changes = [{**row, 'phase': 'expired'} for row in extent_store.elapsed_holds(conn, pool, now, limit)]
    changes.extend({**row, 'phase': 'voided', 'grip': None}
                   for row in booking_store.elapsed(conn, pool, now, limit))
    return changes
