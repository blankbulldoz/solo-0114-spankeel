import time

from . import bookings, controls
from .comparison import compare
from .config import opposite
from .db import databases
from .errors import Rejected


def inspect(pool):
    with databases.connection('control') as conn:
        state = controls.get(conn, pool)
        row = bookings.visible(conn, pool)
        return {**state, **compare(state), 'booking': bookings.public(row) if row else None}


def advance(conn, pool, epoch, *, booking=None, reason='manual'):
    """Move the pool to the candidate. The caller holds the control row lock."""
    state = controls.get(conn, pool)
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
              'sequence': report['replicas'][active]['sequence'], 'reason': reason}
    if booking is not None:
        detail['booking'] = booking
    return {**detail, **controls.record(conn, pool, 'switch', detail)}


def switch(pool, epoch):
    with databases.connection('control') as conn:
        state = controls.get(conn, pool, lock=True)
        if state['epoch'] != epoch:
            raise Rejected('epoch_changed', epoch=state['epoch'])
        # A manual hand-off ends any open booking rather than racing it for the same epoch, but only
        # once the hand-off itself is accepted; a rejected switch leaves the booking intact.
        bookings.reconcile(conn, pool)
        open_row = bookings.pending(conn, pool, lock=True)
        result = advance(conn, pool, epoch)
        if open_row is not None:
            bookings.supersede(conn, pool, open_row, 'manual_switch', result['epoch'], manual_epoch=epoch)
        return result
