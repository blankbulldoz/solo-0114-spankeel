import time

from . import controls
from .comparison import compare
from .config import opposite
from .db import databases
from .errors import Rejected


def inspect(pool):
    with databases.connection('control') as conn:
        state = controls.get(conn, pool, lock=True)
        return {**state, **compare(state)}


def switch(pool, epoch):
    with databases.connection('control') as conn:
        state = controls.get(conn, pool, lock=True)
        if state['epoch'] != epoch:
            raise Rejected('epoch_changed', epoch=state['epoch'])
        if state['paused']:
            raise Rejected('mirror_paused')
        deadline = time.monotonic() + 0.12
        report = compare(state)
        while not report['matched'] and 'sequence' in report['differences'] and time.monotonic() < deadline:
            time.sleep(0.01)
            report = compare(state)
        if not report['matched']:
            raise Rejected('replicas_differ', comparison=report)
        active = opposite(state['active'])
        conn.execute('UPDATE pools SET active=%s,epoch=epoch+1 WHERE pool=%s', (active, pool))
        detail = {'from': state['active'], 'active': active, 'epoch': epoch + 1,
                  'sequence': report['replicas'][active]['sequence']}
        return {**detail, **controls.record(conn, pool, 'switch', detail)}
