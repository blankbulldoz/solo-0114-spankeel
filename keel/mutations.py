from . import controls, extent_store, journal, lease
from .db import databases
from .errors import Rejected
from .identity import fingerprint


def plan(conn, state, action, payload, now):
    """Return (live effects, extra journal fields, extra receipt fields)."""
    pool = state['pool']
    if action == 'reserve':
        changes = lease.reserve(conn, state, payload, now)
        return changes, None, None
    if action == 'group':
        changes, kept = lease.group(conn, state, payload, now)
        note = {'kept': list(kept) if kept else None, 'preferred_lo': payload['preferred_lo'],
                'alignment': payload['alignment'], 'keep_length': payload['keep_length'],
                'members': len(changes)}
        return changes, None, {'group': note}
    if action == 'sweep':
        changes = lease.expire(conn, pool, payload['limit'], now)
    else:
        changes = [lease.transition(extent_store.one(conn, pool, payload['grip']), payload['owner'], action, now)]
    return changes, None, None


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
            changes, extra, receipt_extra = plan(store, state, action, payload, now)
            event = journal.make(state, previous, request, signature, action, changes, now,
                                 extra, receipt_extra)
            extent_store.apply(store, pool, changes)
            journal.append(store, event, replica=False)
            return {**event['receipt'], 'repeated': False}
