from . import clearance, clearance_store, controls, extent_store, journal, lease
from .db import databases
from .errors import Rejected
from .identity import fingerprint

TERMINAL_PHASES = ('released', 'expired')


def plan(conn, state, action, request_id, payload, now):
    if action == 'clearance_register':
        return [], clearance.register(conn, state, request_id, payload, now)
    if action == 'maintenance_claim':
        detail = clearance.claim(conn, state, payload, now)
        return [detail['extent']], {'clearance': detail['clearance']}
    if action == 'clearance_conclude':
        return [], clearance.conclude(conn, state, payload, now)
    return plan_changes(conn, state, action, payload, now), {}


def plan_changes(conn, state, action, payload, now):
    pool = state['pool']
    if action == 'reserve':
        return lease.reserve(conn, state, payload, now)
    if action == 'sweep':
        return lease.expire(conn, pool, payload['limit'], now)
    return [lease.transition(extent_store.one(conn, pool, payload['grip']), payload['owner'], action, now)]


def shrink_windows(conn, pool, changes, now):
    """Every range that leaves the live set reopens inside overlapping windows."""
    updates = []
    windows = clearance_store.active(conn, pool, now)
    if not windows:
        return updates
    for change in changes:
        if change['phase'] not in TERMINAL_PHASES:
            continue
        for window in windows:
            lo, hi = max(change['lo'], window['lo']), min(change['hi'], window['hi'])
            if lo >= hi:
                continue
            record = dict(window)
            record['vacated'] = [list(piece) for piece in clearance_store.merge_range(
                [tuple(piece) for piece in window['vacated']], lo, hi)]
            record['status'] = 'open'
            record['result'] = None
            record['blocking'] = []
            clearance_store.save(conn, pool, record)
            updates.append(record)
    return updates


def write(pool, action, request, payload):
    signature = fingerprint(action, payload)
    with databases.connection('control') as control:
        state = controls.get(control, pool, lock=True)
        with databases.connection(state['active']) as store:
            previous = journal.tip(store, pool, lock=True)
            saved = journal.by_request(store, pool, request)
            if saved:
                if saved['fingerprint'] != signature:
                    raise Rejected('request_payload_conflict')
                return {**saved['body']['receipt'], 'repeated': True}
            now = lease.clock_ms()
            changes, extra = plan(store, state, action, request, payload, now)
            if 'clearance' in extra:
                extra['clearance']['sequence'] = previous['sequence'] + 1
            shrunk = shrink_windows(store, pool, changes, now)
            if shrunk:
                extra['clearance_updates'] = shrunk
            event = journal.make(state, previous, request, signature, action, changes, now, extra)
            if 'clearance' in extra:
                clearance_store.save(store, pool, extra['clearance'])
            for record in shrunk:
                clearance_store.save(store, pool, record)
            extent_store.apply(store, pool, changes)
            journal.append(store, event, replica=False)
            return {**event['receipt'], 'repeated': False}
