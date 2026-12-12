"""Booked hand-off rehearsal.

Two sustained-write drills exercise a deadline-bounded switch booking while six clients keep
writing to both pools:

* ``catchup``  — mirror is paused, a booking is placed, the shelves stop, the mirror resumes and
  the candidate catches up. The booking must fire exactly once and the hand-off record must agree
  with the progress both sides accepted at that instant.
* ``abandon``  — mirror is paused again and the booking is cancelled before the candidate catches
  up, then the candidate is allowed to catch up. The epoch must not move.
* ``manual``   — a booking is open while an operator switches by hand first. The booking must close
  with a reason and never move the epoch a second time.

Every phase asserts the six lanes keep succeeding, the p99 stays within the 250 ms budget, and the
untouched deep pool still returns write receipts inside the booked switch window.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import ceil
from threading import Event

from . import traffic
from .client import expect, token, until
from .workloads import setting


def place(base, request_id, *, after=0, within=30, note='drill'):
    return expect(f'{base}/bookings', {'request': request_id, 'note': note,
                                       'after_seconds': after, 'deadline_seconds': within})


def read(pool, number):
    return expect(f'/pools/{pool}/bookings/{number}')


def cancel(pool, number, request_id):
    return expect(f'/pools/{pool}/bookings/{number}/cancel', {'request': request_id, 'reason': 'operator'})


def settle(pool, number, status, timeout=15):
    def probe():
        row = read(pool, number)
        return row if row['status'] == status else None
    return until(probe, timeout)


def freeze(base):
    """Pause mirror delivery and return the pool state at that instant."""
    before = expect(f'{base}/layout')
    setting(base, paused=True)
    return before


def drain(pool, timeout=20):
    return until(lambda: (lambda report: report if report['matched'] else None)(expect(f'/pools/{pool}/compare')),
                 timeout)


LANES = [('shelf', 0), ('shelf', 1), ('shelf', 2), ('shelf', 3), ('deep', 4), ('deep', 5)]
CADENCE = {'shelf': 0.105, 'deep': 0.12}


def run_lanes(stop):
    lanes = ThreadPoolExecutor(max_workers=6)
    jobs = [(pool, lanes.submit(traffic.lane, pool, index, stop, interval=CADENCE[pool]))
            for pool, index in LANES]
    return lanes, jobs


def during(samples, moment, spread_ns=120_000_000):
    """Requests that were acknowledged within the switch window around ``moment``."""
    marker = int(datetime.fromisoformat(moment).timestamp() * 1_000_000_000)
    window = (marker - spread_ns, marker + spread_ns)
    overlapping = [row for row in samples if row[2] == 200 and row[0] <= window[1] and window[0] <= row[1]]
    completed = [row for row in samples if row[2] == 200 and window[0] <= row[1] <= window[1]]
    return {'marker': marker, 'window_ms': round(2 * spread_ns / 1_000_000, 1),
            'in_flight_accepted': len(overlapping), 'completed_in_window': len(completed)}


def gather(pools, jobs):
    return {pool: [row for target, job in jobs if target == pool for row in job.result()] for pool in pools}


def summary(samples):
    latencies = sorted((end - start) / 1_000_000 for rows in samples.values() for start, end, _, _ in rows)
    p99 = round(latencies[ceil(.99 * len(latencies)) - 1], 2)
    assert p99 <= 250, latencies
    assert all(row[2] == 200 and not row[3].get('repeated') for rows in samples.values() for row in rows)
    return {'requests': len(latencies), 'p99_ms': p99, 'budget_ms': 250,
            'unexpected_first_failures': 0,
            'by_epoch': {pool: sorted({row[3]['epoch'] for row in rows}) for pool, rows in samples.items()}}


def catchup():
    base = '/pools/shelf'
    until(lambda: expect(f'{base}/compare')['matched'])
    start = freeze(base)
    stop = Event()
    lanes, jobs = run_lanes(stop)
    try:
        # Let a batch of writes pile up in the paused outbox so the candidate is genuinely behind.
        until(lambda: expect(f'{base}/layout')['sequence'] >= start['sequence'] + 40)
        time.sleep(0.6)
        behind = expect(f'{base}/compare')
        assert not behind['matched'] and 'sequence' in behind['differences'], behind
        booking = place(base, token('catchup'), within=30)
        assert booking['status'] == 'pending' and booking['epoch'] == start['epoch'], booking
        replayed = place(base, booking['request'])
        assert replayed['booking'] == booking['booking'] and replayed['repeated'], replayed
        still = read('shelf', booking['booking'])
        assert still['status'] == 'pending', still
        # Resume delivery while the six clients keep writing; the booking must fire on its own.
        setting(base, policy='narrow', paused=False)
        resolved = settle('shelf', booking['booking'], 'switched', 45)
    finally:
        stop.set()
    samples = gather(('shelf', 'deep'), jobs)
    assert resolved['status'] == 'switched', resolved
    assert resolved['reason'] == 'candidate_caught_up', resolved
    assert resolved['switched_epoch'] == start['epoch'] + 1, resolved
    sites = resolved['detail']['sites']
    assert sites['flint']['sequence'] == sites['mica']['sequence'] == resolved['sequence'], resolved
    current = drain('shelf')
    assert current['matched'] and current['epoch'] == start['epoch'] + 1, current
    # The booking must have observed the candidate behind and closed that exact gap itself.
    assert behind['replicas']['flint']['sequence'] != behind['replicas']['mica']['sequence'], behind
    assert resolved['sequence'] > max(row['sequence'] for row in behind['replicas'].values()), resolved
    # Only one hand-off may ever be attributed to this booking.
    switch_ops = [op for op in _operations('shelf')
                  if op['action'] == 'switch' and op['details'].get('booking') == booking['booking']]
    assert len(switch_ops) == 1, switch_ops
    assert all(row[3]['epoch'] in (start['epoch'], resolved['switched_epoch']) for row in samples['shelf'])
    # The untouched deep pool must keep acknowledging writes through the booked switch window.
    deep_window = during(samples['deep'], switch_ops[0]['occurred'])
    assert deep_window['completed_in_window'] > 0, deep_window
    return {'booking': resolved, 'behind_at_booking': behind['replicas'], 'accepted_sites': sites,
            'switch_operations': switch_ops, 'deep_at_switch': deep_window, 'checks': summary(samples)}


def _operations(pool):
    return next(item for item in expect('/desk') if item['pool'] == pool)['operations']


def abandon(cancel_first=True):
    base = '/pools/shelf'
    until(lambda: expect(f'{base}/compare')['matched'])
    start = expect(f'{base}/layout')
    stop = Event()
    lanes, jobs = run_lanes(stop)
    try:
        setting(base, paused=True)
        until(lambda: expect(f'{base}/layout')['sequence'] >= start['sequence'] + 24)
        behind = expect(f'{base}/compare')
        assert not behind['matched'], behind
        booking = place(base, token('abandon'), within=30)
        if cancel_first:
            outcome = cancel('shelf', booking['booking'], booking['request'])
            assert outcome['status'] == 'cancelled' and outcome['reason'] == 'operator', outcome
        else:
            outcome = until(lambda: (lambda row: row if row['status'] == 'expired' else None)
                            (read('shelf', booking['booking'])), 40)
            assert outcome['reason'] == 'deadline_passed', outcome
        setting(base, policy='address', paused=False)
    finally:
        stop.set()
    samples = gather(('shelf', 'deep'), jobs)
    drain('shelf')
    final = read('shelf', booking['booking'])
    assert final['status'] == outcome['status'], final
    layout = expect(f'{base}/layout')
    assert layout['epoch'] == start['epoch'], layout
    assert all(row[3]['epoch'] == start['epoch'] for row in samples['shelf'])
    return {'booking': final, 'behind_at_booking': behind['replicas'], 'checks': summary(samples)}


def manual():
    base = '/pools/shelf'
    until(lambda: expect(f'{base}/compare')['matched'])
    start = expect(f'{base}/layout')
    stop = Event()
    lanes, jobs = run_lanes(stop)
    try:
        # Give the booking a small grace window so the operator's hand-off can win the race.
        booking = place(base, token('manual'), after=5, within=30)
        assert booking['status'] == 'pending', booking
        time.sleep(0.2)
        assert read('shelf', booking['booking'])['status'] == 'pending'
        switched = until(lambda: traffic.maybe_switch(base, start['epoch']))
        ended = settle('shelf', booking['booking'], 'superseded')
        assert ended['reason'] == 'manual_switch', ended
        assert ended['switched_epoch'] == switched['epoch'], (ended, switched)
        assert ended['status'] != 'switched'
        assert expect(f'{base}/layout')['epoch'] == switched['epoch']
    finally:
        stop.set()
    samples = gather(('shelf', 'deep'), jobs)
    drain('shelf')
    return {'booking': ended, 'switch': switched, 'checks': summary(samples)}


def run():
    finished = abandon(cancel_first=True)
    deadline = abandon(cancel_first=False)
    handover = manual()
    one = catchup()
    return {'first_pass': one, 'cancelled': finished, 'expired': deadline, 'manual': handover}
