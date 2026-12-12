from . import bus, controls, journal
from .config import opposite
from .db import databases
from .errors import Rejected


def publish(pool, sequence):
    with databases.connection('control') as control:
        state = controls.get(control, pool, lock=True)
        with databases.connection(state['active'], snapshot=True) as store:
            event = journal.event_at(store, pool, sequence)
            if not event:
                raise Rejected('unknown_sequence', 404)
        with databases.connection(opposite(event['origin'])) as peer:
            if journal.event_at(peer, pool, sequence) != event:
                raise Rejected('not_yet_replicated')
        message = bus.replay(event)
        detail = {'sequence': sequence, 'message': message}
        return {**detail, **controls.record(control, pool, 'replay', detail)}
