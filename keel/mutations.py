from . import controls, extent_store, journal, lease, relocate
from .db import databases
from .errors import Rejected
from .identity import fingerprint


def plan_changes(conn, state, action, payload, now):
    pool = state['pool']
    if action == 'reserve':
        return lease.reserve(conn, state, payload, now)
    if action == 'sweep':
        return lease.expire(conn, pool, payload['limit'], now)
    if action == 'relocate_begin':
        return relocate.begin(conn, state, payload, now)
    if action == 'relocate_complete':
        return relocate.finish(conn, pool, payload, now)
    if action == 'relocate_cancel':
        return relocate.cancel(conn, pool, payload, now)
    return [lease.transition(conn, pool, extent_store.one(conn, pool, payload['grip']),
                             payload['owner'], action, now, payload.get('lo'))]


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
            changes = plan_changes(store, state, action, payload, now)
            event = journal.make(state, previous, request, signature, action, changes, now)
            extent_store.apply(store, pool, changes)
            journal.append(store, event, replica=False)
            return {**event['receipt'], 'repeated': False}
