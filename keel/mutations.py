from . import controls, extent_store, journal, lease, maintenance
from .db import databases
from .errors import Rejected
from .identity import fingerprint


def plan_changes(conn, state, action, request, payload, now):
    pool = state['pool']
    if action == 'reserve':
        return lease.reserve(conn, state, payload, now), None
    if action == 'sweep':
        return lease.expire(conn, pool, payload['limit'], now), None
    if action == 'fault':
        return [], maintenance.report(state, request, payload)
    if action == 'retest':
        return [], maintenance.retest(conn, state, request, payload)
    return [lease.transition(extent_store.one(conn, pool, payload['grip']), payload['owner'], action, now)], None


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
            changes, upkeep = plan_changes(store, state, action, request, payload, now)
            event = journal.make(state, previous, request, signature, action, changes, now, upkeep)
            extent_store.apply(store, pool, changes)
            maintenance.apply(store, pool, upkeep)
            journal.append(store, event, replica=False)
            return {**event['receipt'], 'repeated': False}
