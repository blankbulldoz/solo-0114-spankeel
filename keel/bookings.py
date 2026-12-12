import psycopg
from psycopg.types.json import Jsonb

from . import controls
from .comparison import compare
from .db import databases
from .errors import Rejected

PENDING = 'pending'
FIELDS = ('number,pool,request,fingerprint,epoch,not_before,deadline,status,reason,switched_epoch,sequence,'
          'detail,created,resolved')


def get(conn, pool, number):
    row = conn.execute(f'SELECT {FIELDS} FROM bookings WHERE pool=%s AND number=%s',
                       (pool, number)).fetchone()
    if row is None:
        raise Rejected('unknown_booking', 404)
    return row


def by_request(conn, pool, request):
    return conn.execute(f'SELECT {FIELDS} FROM bookings WHERE pool=%s AND request=%s',
                        (pool, request)).fetchone()


def pending(conn, pool, *, lock=False):
    suffix = ' FOR UPDATE' if lock else ''
    return conn.execute(f"SELECT {FIELDS} FROM bookings WHERE pool=%s AND status='pending'" + suffix,
                        (pool,)).fetchone()


def listing(conn, pool, limit=20):
    return conn.execute(f'SELECT {FIELDS} FROM bookings WHERE pool=%s ORDER BY number DESC LIMIT %s',
                        (pool, limit)).fetchall()


def visible(conn, pool):
    """The row shown on the desk: the open booking, else the most recently resolved one."""
    return conn.execute(f'SELECT {FIELDS} FROM bookings WHERE pool=%s '
                        "ORDER BY (status='pending') DESC, number DESC LIMIT 1", (pool,)).fetchone()


def record(conn, pool, number, outcome):
    detail = {'booking': number, 'status': outcome['status'], 'reason': outcome['reason'],
              'epoch': outcome['epoch'], 'switched_epoch': outcome['switched_epoch'],
              'sequence': outcome['sequence'], 'sites': outcome['detail'].get('sites')}
    return controls.record(conn, pool, 'booking', detail)


def settle(conn, pool, row, status, *, reason=None, switched_epoch=None, sequence=None, detail=None):
    """Close an open booking exactly once; the pending guard is the idempotency fence."""
    changed = conn.execute(
        'UPDATE bookings SET status=%s, reason=%s, switched_epoch=%s, sequence=%s, '
        'detail=detail || %s, resolved=clock_timestamp() '
        "WHERE pool=%s AND number=%s AND status='pending' RETURNING " + FIELDS,
        (status, reason, switched_epoch, sequence, Jsonb(detail or {}), pool, row['number'])).fetchone()
    if changed is None:
        return None
    record(conn, pool, row['number'], changed)
    return changed


def progress(state):
    report = compare(state)
    sites = report['replicas']
    return {'matched': report['matched'], 'differences': report['differences'],
            'sites': {site: {'sequence': value['sequence'], 'journal_digest': value['journal_digest'],
                             'extent_digest': value['extent_digest']}
                      for site, value in sites.items()}}


def supersede(conn, pool, row, reason, epoch, **extra):
    return settle(conn, pool, row, 'superseded', reason=reason, switched_epoch=epoch,
                  detail={'superseded_by_epoch': epoch, **extra})


def fire(conn, pool, row, state):
    """Commit the booked hand-off if both sides already accept the same progress.

    The caller holds the pool's control row, so no new write can enter the active store while the
    candidate is inspected and the epoch advanced. The caller polls: a booking never waits on the
    row lock, so an uncaught candidate costs the pool nothing and the next pass retries.
    """
    from . import handoff
    report = progress(state)
    if not report['matched']:
        return None
    try:
        result = handoff.advance(conn, pool, row['epoch'], booking=row['number'], reason='booking')
    except Rejected as exc:
        if exc.code == 'epoch_changed':
            return supersede(conn, pool, row, 'epoch_changed', state['epoch'], error=exc.code)
        if exc.code == 'replicas_differ':
            return None
        raise
    return settle(conn, pool, row, 'switched', reason='candidate_caught_up',
                  switched_epoch=result['epoch'], sequence=result['sequence'],
                  detail={'sites': report['sites'], 'from': result['from'], 'active': result['active']})


def reconcile(conn, pool):
    """Close or advance the pool's open booking. Runs under the control row lock."""
    state = controls.get(conn, pool, lock=True)
    return reconcile_locked(conn, pool, state)


def reconcile_locked(conn, pool, state=None):
    state = state or controls.get(conn, pool)
    row = pending(conn, pool, lock=True)
    if row is None:
        return None
    if state['epoch'] != row['epoch']:
        return supersede(conn, pool, row, 'epoch_changed', state['epoch'])
    now = conn.execute('SELECT clock_timestamp() AS now').fetchone()['now']
    if now >= row['deadline']:
        # A deadline is absolute: a booking that could not be honoured in time never fires later.
        return settle(conn, pool, row, 'expired', reason='deadline_passed')
    if state['paused'] or now < row['not_before']:
        return None
    return fire(conn, pool, row, state)


def attempt(pool):
    """One scheduling pass for a pool, used by the mirror loop and by read paths.

    Never blocks on a busy pool: the write that holds the control row is exactly what the booking
    is waiting on, so a pass that cannot take the row returns and the next batch retries.
    """
    try:
        with databases.connection('control') as conn:
            state = controls.get(conn, pool, lock=True, nowait=True)
            return reconcile_locked(conn, pool, state)
    except psycopg.errors.LockNotAvailable:
        return None


def attempt_all():
    """Best-effort pass for every pool on the desk; a busy pool is skipped, not delayed."""
    with databases.connection('control') as conn:
        pools = [state['pool'] for state in controls.pools(conn)]
    for pool in pools:
        attempt(pool)


def create(pool, request, fingerprint, after_seconds, deadline_seconds, note):
    with databases.connection('control') as conn:
        controls.get(conn, pool, lock=True)
        # Resolve an overdue, epoch-stale or cancellable predecessor before admitting a new one.
        reconcile(conn, pool)
        open_row = pending(conn, pool, lock=False)
        if open_row is not None:
            if open_row['request'] == request and open_row['fingerprint'] == fingerprint:
                return {**public(open_row), 'repeated': True}
            raise Rejected('booking_exists', booking=open_row['number'], booking_status=open_row['status'])
        saved = by_request(conn, pool, request)
        if saved is not None:
            if saved['fingerprint'] != fingerprint:
                raise Rejected('request_payload_conflict')
            return {**public(saved), 'repeated': True}
        state = controls.get(conn, pool)
        row = conn.execute(
            "INSERT INTO bookings(pool,request,fingerprint,epoch,not_before,deadline,status,detail) "
            f"VALUES (%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s),"
            f"clock_timestamp()+make_interval(secs=>%s),'pending',%s) RETURNING {FIELDS}",
            (pool, request, fingerprint, state['epoch'], after_seconds, deadline_seconds,
             Jsonb({'note': note or '', 'sites': None}))).fetchone()
        record(conn, pool, row['number'], row)
        return {**public(row), 'repeated': False}


def cancel(pool, number, reason):
    with databases.connection('control') as conn:
        controls.get(conn, pool, lock=True)
        row = get(conn, pool, number)
        if row['status'] != PENDING:
            return {**public(row), 'repeated': True}
        changed = settle(conn, pool, row, 'cancelled', reason=reason)
        if changed is None:
            return {**public(get(conn, pool, number)), 'repeated': True}
        return {**public(changed), 'repeated': False}


def public(row):
    return {'booking': row['number'], 'pool': row['pool'], 'request': row['request'],
            'epoch': row['epoch'], 'not_before': row['not_before'].isoformat(),
            'deadline': row['deadline'].isoformat(), 'status': row['status'],
            'reason': row['reason'], 'switched_epoch': row['switched_epoch'],
            'sequence': row['sequence'], 'detail': row['detail'],
            'created': row['created'].isoformat(), 'resolved': row['resolved'].isoformat()
            if row['resolved'] else None}
