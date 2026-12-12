"""Clearance-window maintenance drills.

Two independent drills exercise the shelf pool clearance over [96, 160):

* drill A ("both_release"): both in-window holders leave before the deadline,
  so the maintenance request claims the whole extent once.
* drill B ("one_release"): only one holder leaves; the deadline handoff lists
  the remaining blocking grip, while ordinary reservations reuse the freed
  portion inside the window.

Each drill performs a site switch before the deadline and re-submits the
clearance registration to prove the same window survives routing changes.
Continuous ordinary traffic stays open around the window; p99 is measured on
accepted writes and must stay within 250 ms.  The deep pool keeps serving
successful writes until after the window ends.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event

from .client import expect, request, token, until
from .evidence import reconcile
from .workloads import convergence, reserve

WINDOW_LO, WINDOW_HI = 96, 160
BUDGET_MS = 250


def now_ms():
    return time.time_ns() // 1_000_000


def traffic_lane(pool, worker, stop, samples):
    base = f'/pools/{pool}'
    owner = token(f'clear-writer-{worker}')
    stop.wait(worker * 0.01)
    while not stop.is_set():
        args = {'owner': owner, 'request': token('hold'),
                'length': 12, 'alignment': 16, 'hold_seconds': 30}
        started = time.time_ns()
        status, result = request(f'{base}/reserve', args)
        ended = time.time_ns()
        samples.append((started, ended, status, result))
        if status == 200:
            grip = result['changes'][0]['grip']
            request(f'{base}/grips/confirm', {'owner': owner, 'request': token('commit'), 'grip': grip})
            request(f'{base}/grips/release', {'owner': owner, 'request': token('drop'), 'grip': grip})
        stop.wait(0.08)


def place_window_holders(base, owner):
    """Two ordinary holders occupying disjoint pieces inside [96,160)."""
    # Occupy the low prefix so address-first placement lands inside the window,
    # then free the prefix again; adjacent-but-disjoint ranges stay allocatable.
    prefix = []
    for lo in (0, 32, 64):
        _, held = reserve(base, owner, 32, 32)
        assert held['changes'][0]['lo'] == lo, held
        prefix.append(held['changes'][0])
    _, in_a = reserve(base, owner, 32, 32)
    _, in_b = reserve(base, owner, 32, 32)
    assert [in_a['changes'][0]['lo'], in_b['changes'][0]['lo']] == [96, 128], (in_a, in_b)
    for receipt in (in_a, in_b):
        expect(f'{base}/grips/confirm',
               {'owner': owner, 'request': token('commit-in'), 'grip': receipt['changes'][0]['grip']})
    for extent in prefix:
        expect(f'{base}/grips/cancel',
               {'owner': owner, 'request': token('cancel-prefix'), 'grip': extent['grip']})
    return in_a['changes'][0], in_b['changes'][0]


def register_window(base, payload, *, status=200, code=None):
    actual, result = request(f'{base}/clearances', payload)
    assert actual == status and (code is None or result.get('error') == code), (actual, result)
    return result


def drill(name, *, both_release, window_seconds):
    base = '/pools/shelf'
    owner = token(f'clearance-{name}')
    initial = expect(f'{base}/layout')
    assert not initial['extents'], 'clearance drills need an empty shelf; use an isolated rehearsal project'
    layout_holder = place_window_holders(base, owner)
    grip_a, grip_b = layout_holder
    stop = Event()
    samples = {'shelf': [], 'deep': []}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(traffic_lane, 'shelf', 0, stop, samples['shelf'])]
        jobs += [pool.submit(traffic_lane, 'deep', index, stop, samples['deep']) for index in range(2)]
        try:
            start_ms = now_ms()
            register_payload = {'request': token('register'), 'lo': WINDOW_LO, 'hi': WINDOW_HI,
                                'start_ms': start_ms, 'end_ms': start_ms + window_seconds * 1000}
            registered = register_window(base, register_payload)
            clearance_id = registered['clearance']['request']
            assert registered['clearance']['status'] == 'open'
            # New ordinary reservations must avoid the window; adjacent ranges still allocate.
            _, neighbor = reserve(base, owner, 32, 32)
            neighbor_lo, neighbor_hi = neighbor['changes'][0]['lo'], neighbor['changes'][0]['hi']
            assert neighbor_hi <= WINDOW_LO or neighbor_lo >= WINDOW_HI, neighbor
            # Every advertised gap must stay clear of the registered window.
            for gap in expect(f'{base}/layout?alignment=32')['gaps']:
                assert gap['hi'] <= WINDOW_LO or gap['lo'] >= WINDOW_HI, gap
            until(lambda: convergence(base))
            # Existing holders keep their leases; claiming the maintenance extent is blocked.
            blocked = expect(f'{base}/maintenance/claim',
                             {'request': token('claim-blocked'), 'clearance': clearance_id,
                              'owner': 'maintenance'}, status=409, code='clearance_blocked')
            assert set(blocked['blocking']) == {grip_a['grip'], grip_b['grip']}, blocked

            # Switch before the deadline, then re-submit the identical registration.
            epoch = expect(f'{base}/layout')['epoch']
            switched = until(lambda: _try_switch(base, epoch))
            repeat = register_window(base, register_payload)
            assert repeat['repeated'] is True
            assert repeat['clearance']['request'] == clearance_id
            assert repeat['sequence'] == registered['sequence'], (repeat, registered)
            assert repeat['site'] == registered['site']
            # The window exists on both sites with the same identity and sequence.
            until(lambda: _window_replicated(base, clearance_id, registered['sequence']))
            view = expect(f'{base}/clearances/{clearance_id}')
            assert view['request'] == clearance_id and view['status'] == 'open'
            assert view['sequence'] == registered['sequence']

            # A different body on the same request number must conflict.
            register_window(base, {**register_payload, 'hi': WINDOW_HI + 16},
                            status=409, code='request_payload_conflict')

            # The blocking grips stay visible through the live layout.
            live = expect(f'{base}/layout?alignment=32')
            live_grips = {extent['grip'] for extent in live['extents']}
            assert {grip_a['grip'], grip_b['grip']} <= live_grips

            if both_release:
                for grip in (grip_a, grip_b):
                    expect(f'{base}/grips/release',
                           {'owner': owner, 'request': token('release-in'), 'grip': grip['grip']})
                until(lambda: convergence(base))
                claim_request = token('claim-ok')
                claim_args = {'request': claim_request, 'clearance': clearance_id, 'owner': 'maintenance'}
                claim = expect(f'{base}/maintenance/claim', claim_args)
                maintenance = claim['changes'][0]
                assert [maintenance['lo'], maintenance['hi']] == [WINDOW_LO, WINDOW_HI], claim
                assert maintenance['phase'] == 'maintenance'
                # Idempotent re-submission of the same claim keeps the same grip.
                claim_again = expect(f'{base}/maintenance/claim', claim_args)
                assert claim_again['repeated'] is True
                assert claim_again['changes'][0]['grip'] == maintenance['grip']
                expected_result = 'vacant'
            else:
                expect(f'{base}/grips/release',
                       {'owner': owner, 'request': token('release-one'), 'grip': grip_a['grip']})
                until(lambda: convergence(base))
                # One holder remains: claim still reports the blocking grip on the desk path.
                blocked_one = expect(f'{base}/maintenance/claim',
                                     {'request': token('claim-one'), 'clearance': clearance_id,
                                      'owner': 'maintenance'}, status=409, code='clearance_blocked')
                assert blocked_one['blocking'] == [grip_b['grip']], blocked_one
                # The layout must advertise the freed [96,128) portion again while
                # the still-held [128,160) portion keeps no usable gap.
                partial = expect(f'{base}/layout?alignment=16')
                assert any(gap['lo'] <= WINDOW_LO and gap['hi'] >= grip_b['lo']
                           and gap['aligned_room'] >= 16 for gap in partial['gaps']), partial
                assert all(gap['lo'] >= grip_b['hi'] or gap['hi'] <= grip_b['lo']
                           for gap in partial['gaps']), partial
                # Traffic keeps reshaping outside gaps; repeatedly pin the outside
                # prefix until an ordinary reservation lands in the vacated portion.
                revision = partial['settings_revision']
                expect(f'{base}/settings', {'revision': revision, 'policy': 'narrow', 'paused': False})
                fillers = []
                reused_extent = None
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    current = expect(f'{base}/layout?alignment=16')
                    bridge = next((gap for gap in current['gaps']
                                   if gap['lo'] < WINDOW_LO < gap['hi'] and gap['aligned_room'] >= 16), None)
                    if bridge is not None:
                        _, held = reserve(base, owner, 16, 16)
                        fillers.append(held['changes'][0])
                        continue
                    status, reused = request(f'{base}/reserve',
                        {'owner': owner, 'request': token('reuse'), 'length': 32,
                         'alignment': 16, 'hold_seconds': 30})
                    assert status == 200, reused
                    extent = reused['changes'][0]
                    if WINDOW_LO <= extent['lo'] and extent['hi'] <= grip_b['lo']:
                        reused_extent = extent
                        break
                    request(f'{base}/grips/cancel',
                            {'owner': owner, 'request': token('cancel-miss'), 'grip': extent['grip']})
                assert reused_extent is not None, 'ordinary traffic never reused the vacated portion'
                expect(f'{base}/grips/cancel',
                       {'owner': owner, 'request': token('cancel-reused'),
                        'grip': reused_extent['grip']})
                for extent in fillers:
                    request(f'{base}/grips/cancel',
                            {'owner': owner, 'request': token('cancel-filler'), 'grip': extent['grip']})
                expected_result = 'blocked'

            # Wait for the deadline, then hand off the clearance result.
            sleep_ms = register_payload['end_ms'] - now_ms() + 250
            time.sleep(max(sleep_ms / 1000, 0.05))
            conclude_request = token('conclude')
            conclude_args = {'request': conclude_request, 'clearance': clearance_id,
                             'owner': 'maintenance'}
            handoff = expect(f'{base}/maintenance/conclude', conclude_args)
            assert handoff['clearance']['status'] == 'closed'
            assert handoff['clearance']['result'] == expected_result, handoff
            if expected_result == 'blocked':
                assert handoff['clearance']['blocking'] == [grip_b['grip']], handoff
            # Concluding again returns the same immutable handoff.
            handoff_again = expect(f'{base}/maintenance/conclude', conclude_args)
            assert handoff_again['repeated'] is True
            assert handoff_again['clearance'] == handoff['clearance']

            # After the deadline the window no longer blocks ordinary placement:
            # its whole range is advertised as available again (any maintenance
            # claim remains an ordinary committed-like extent until released).
            after_layout = expect(f'{base}/layout?alignment=32')
            assert after_layout['clearances'] == [], after_layout
            window_extents = [extent for extent in after_layout['extents']
                              if extent['lo'] == WINDOW_LO and extent['hi'] == WINDOW_HI]
            if expected_result == 'blocked':
                assert not window_extents, after_layout
                # The remaining holder is still live; the freed portion stays available.
                assert any(extent['grip'] == grip_b['grip'] for extent in after_layout['extents'])
                assert any(gap['lo'] <= WINDOW_LO and gap['hi'] >= grip_b['lo']
                           for gap in after_layout['gaps']), after_layout
            else:
                assert window_extents and window_extents[0]['phase'] == 'maintenance', after_layout
            _, post = reserve(base, owner, 16, 16)
            assert post['changes'][0]['lo'] >= 0
            expect(f'{base}/grips/cancel',
                   {'owner': owner, 'request': token('cancel-post'),
                    'grip': post['changes'][0]['grip']})
        finally:
            stop.set()
        for job in jobs:
            job.result()

    window_end = register_payload['end_ms']
    until(lambda: convergence(base))
    deep_after = expect('/pools/deep/reserve',
                        {'owner': token('deep-probe'), 'request': token('deep-ok'),
                         'length': 16, 'alignment': 16, 'hold_seconds': 20})
    assert deep_after['accepted_ms'] >= window_end, deep_after
    deep_grip = deep_after['changes'][0]
    expect('/pools/deep/grips/cancel',
           {'owner': deep_after['changes'][0]['owner'], 'request': token('deep-cancel'),
            'grip': deep_grip['grip']})

    all_samples = samples['shelf'] + samples['deep']
    accepted = [row for row in all_samples if row[2] == 200]
    latencies = sorted((end - start) / 1_000_000 for start, end, _, _ in accepted)
    p99 = round(latencies[ceil(.99 * len(latencies)) - 1], 2)
    assert p99 <= BUDGET_MS, p99
    failures = [row for row in all_samples if row[2] != 200]
    # Shelf lanes may hit 409 only from window avoidance under tight fragmentation; none expected here.
    assert not failures, failures[:3]
    # Continuous deep traffic must have produced accepted writes covering the window end.
    deep_accepted = [row for row in samples['deep'] if row[2] == 200]
    assert deep_accepted and max(row[1] for row in deep_accepted) / 1_000_000 >= window_end

    check = reconcile(base, 4096, [row[3] for row in samples['shelf'] if row[2] == 200])
    return {'drill': name, 'clearance': clearance_id, 'window': [WINDOW_LO, WINDOW_HI],
            'switch': {'from': switched['from'], 'active': switched['active'], 'epoch': switched['epoch']},
            'result': expected_result, 'neighbor_reserved_at': neighbor_lo,
            'requests': len(all_samples), 'p99_ms': p99, 'budget_ms': BUDGET_MS,
            'window_end_ms': window_end,
            'deep_receipt_sequence': deep_after['sequence'], 'replica_check': check}


def _window_replicated(base, clearance_id, sequence):
    from .evidence import chain
    for site in ('flint', 'mica'):
        events = chain(base, site)
        match = [item for item in events
                 if item['receipt'].get('clearance', {}).get('request') == clearance_id]
        if not match or match[0]['receipt']['sequence'] != sequence:
            return None
        if match[0]['receipt']['action'] != 'clearance_register':
            return None
    return True


def _try_switch(base, epoch):
    status, response = request(f'{base}/switch', {'epoch': epoch})
    if status == 200:
        return response
    if status == 409 and response.get('error') == 'replicas_differ':
        return None
    raise RuntimeError(f'unexpected switch response: {status} {response}')


def run_clearance():
    start = expect('/pools/shelf/layout')
    report_a = drill('both_release', both_release=True, window_seconds=30)
    _reset_shelf()
    report_b = drill('one_release', both_release=False, window_seconds=30)
    _reset_shelf()
    return {'started_epoch': start['epoch'], 'drills': [report_a, report_b]}


def _reset_shelf():
    layout = expect('/pools/shelf/layout')
    for extent in layout['extents']:
        body = {'owner': extent['owner'], 'request': token('reset'), 'grip': extent['grip']}
        if extent['phase'] == 'held':
            request('/pools/shelf/grips/cancel', body)
        else:
            request('/pools/shelf/grips/release', body)
    current = expect('/pools/shelf/layout')
    if current['policy'] != 'address':
        request('/pools/shelf/settings',
                {'revision': current['settings_revision'], 'policy': 'address', 'paused': False})
    final = expect('/pools/shelf/layout')
    assert not final['extents'], final
    until(lambda: convergence('/pools/shelf'))
