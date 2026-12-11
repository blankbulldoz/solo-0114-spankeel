import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event

from .client import expect, token, until
from .evidence import reconcile
from .traffic import lane
from .workloads import change, convergence as converge, reserve, setting

BASE = '/pools/shelf'
DEEP = '/pools/deep'


def file_fault(accepted, lo, hi, recorded_ms):
    receipt = expect(f'{BASE}/faults', {'request': token('fault'), 'lo': lo, 'hi': hi,
                                        'recorded_ms': recorded_ms})
    accepted.append(receipt)
    return receipt


def file_retest(accepted, lo, hi, collected_ms, request=None):
    body = {'request': request or token('retest'), 'lo': lo, 'hi': hi, 'collected_ms': collected_ms}
    receipt = expect(f'{BASE}/retests', body)
    accepted.append(receipt)
    return receipt


def apply_span(accepted, owner, length, alignment):
    _, receipt = reserve(BASE, owner, length, alignment)
    accepted.append(receipt)
    return receipt


def settle(accepted, action, extent):
    accepted.append(change(BASE, action, extent))


def held():
    return expect(f'{BASE}/isolation')['held']


def released_faults(receipt):
    return [row['fault'] for row in receipt['maintenance']['releases']]


def overlap_run(accepted, second_collected_ms):
    # Two overlapping faults and identical retest coverage; only the second
    # retest's collection time differs between replays.
    first_fault = file_fault(accepted, 0, 64, 1000)['request']
    first_retest = file_retest(accepted, 0, 64, 2000)
    second_fault = file_fault(accepted, 32, 96, 3000)['request']
    second_retest = file_retest(accepted, 0, 96, second_collected_ms)
    return first_fault, first_retest, second_fault, second_retest


def run():
    accepted = []
    layout = expect(f'{BASE}/layout')
    if layout['extents']:
        raise RuntimeError('maintenance requires a pool without live extents; use a rehearsal Compose project')
    if held():
        raise RuntimeError('maintenance requires a pool without held isolation; use a rehearsal Compose project')
    if layout['policy'] != 'address':
        setting(BASE, policy='address')
    owner = token('mend')

    # First replay: the second retest was collected before the newer fault.
    first_fault, first_retest, second_fault, early = overlap_run(accepted, 2500)
    assert released_faults(first_retest) == [first_fault]
    assert early['maintenance']['releases'] == []
    assert held() == [{'lo': 32, 'hi': 96, 'faults': [second_fault]}]
    probe = apply_span(accepted, owner, 64, 32)
    assert probe['changes'][0]['lo'] == 96, probe
    settle(accepted, 'cancel', probe['changes'][0])
    # Re-casting the first retest must not cancel the later fault.
    repeat = file_retest(accepted, 0, 64, 2000, request=first_retest['request'])
    assert repeat['repeated'] and repeat['sequence'] == first_retest['sequence']
    recast = file_retest(accepted, 0, 64, 2000)
    assert recast['maintenance']['releases'] == []
    assert held() == [{'lo': 32, 'hi': 96, 'faults': [second_fault]}]
    sweep = file_retest(accepted, 0, 4096, 999999)
    assert released_faults(sweep) == [second_fault]
    assert held() == []

    # Second replay: only the second retest's collection time moves past the newer fault.
    first_fault_2, first_retest_2, second_fault_2, late = overlap_run(accepted, 3500)
    assert released_faults(first_retest_2) == [first_fault_2]
    assert released_faults(late) == [second_fault_2]
    assert held() == []
    grip1 = apply_span(accepted, owner, 64, 32)
    assert grip1['changes'][0]['lo'] == 0, grip1
    settle(accepted, 'confirm', grip1['changes'][0])

    stop = Event()
    jobs = {'deep': [], 'shelf': []}
    with ThreadPoolExecutor(max_workers=4) as workers:
        jobs['deep'] = [workers.submit(lane, 'deep', index, stop) for index in (2, 3)]
        try:
            # A still-held fault keeps its segments withheld across the handoff.
            third_fault = file_fault(accepted, 256, 320, 4000)['request']
            fill = apply_span(accepted, owner, 192, 64)
            assert fill['changes'][0]['lo'] == 64, fill
            probe = apply_span(accepted, owner, 64, 64)
            assert probe['changes'][0]['lo'] == 320, probe
            settle(accepted, 'cancel', probe['changes'][0])
            report = until(lambda: converge(BASE))
            switched = expect(f'{BASE}/switch', {'epoch': report['epoch']})
            assert switched['active'] != report['active']
            probe = apply_span(accepted, owner, 64, 64)
            assert probe['changes'][0]['lo'] == 320, probe
            settle(accepted, 'cancel', probe['changes'][0])
            release = file_retest(accepted, 256, 320, 4500)
            assert released_faults(release) == [third_fault]
            probe = apply_span(accepted, owner, 64, 64)
            assert probe['changes'][0]['lo'] == 256, probe
            settle(accepted, 'cancel', probe['changes'][0])
            settle(accepted, 'cancel', fill['changes'][0])
            grip2 = apply_span(accepted, owner, 64, 32)
            assert grip2['changes'][0]['lo'] == 64, grip2
            settle(accepted, 'release', grip1['changes'][0])
            grip3 = apply_span(accepted, owner, 64, 32)
            assert grip3['changes'][0]['lo'] == 0, grip3
            assert grip3['changes'][0]['grip'] != grip1['changes'][0]['grip']
            for receipt in (grip2, grip3):
                assert receipt['site'] == switched['active'] and receipt['epoch'] == switched['epoch']
            settle(accepted, 'cancel', grip2['changes'][0])
            settle(accepted, 'cancel', grip3['changes'][0])
            # Old retest receipts still name the tickets they released.
            old = expect(f'{BASE}/receipts/{first_retest_2["request"]}')
            assert old['site'] == report['active'] and released_faults(old) == [first_fault_2]
            old = expect(f'{BASE}/receipts/{late["request"]}')
            assert old['site'] == report['active'] and released_faults(old) == [second_fault_2]
            ticket = {row['fault']: row for row in expect(f'{BASE}/isolation')['faults']}[third_fault]
            assert ticket['held'] == []
            assert ticket['released'] == [{'retest': release['request'], 'lo': 256, 'hi': 320,
                                           'collected_ms': 4500}]

            jobs['shelf'] = [workers.submit(lane, 'shelf', index, stop) for index in (0, 1)]
            # Sixty-four overlapping maintenance records returned and re-applied piece by piece.
            started = time.time_ns()
            tickets = [file_fault(accepted, 2048 + 4 * index, 4096 - 4 * index, 10000 + index)['request']
                       for index in range(64)]
            for chunk in range(8):
                lo = 2048 + 256 * chunk
                piece = file_retest(accepted, lo, lo + 256, 20000)
                assert len(piece['maintenance']['releases']) == 64, piece
                probe = apply_span(accepted, owner, 128, 128)
                settle(accepted, 'cancel', probe['changes'][0])
            finished = time.time_ns()
            state = {row['fault']: row for row in expect(f'{BASE}/isolation')['faults']}
            assert all(state[ticket]['held'] == [] for ticket in tickets)
            assert sum(len(state[ticket]['released']) for ticket in tickets) == 512
            assert held() == []
        finally:
            stop.set()
    samples = {pool: [row for job in jobs[pool] for row in job.result()] for pool in jobs}

    until(lambda: converge(BASE))
    until(lambda: converge(DEEP))
    latencies = sorted((end - start) / 1_000_000 for rows in samples.values() for start, end, _, _ in rows)
    p99 = round(latencies[ceil(.99 * len(latencies)) - 1], 2)
    assert p99 <= 250, latencies
    deep_during = sum(start >= started and end <= finished for start, end, _, _ in samples['deep'])
    assert deep_during, 'deep pool writes stalled during maintenance'
    checks = {'shelf': reconcile(BASE, 4096, accepted + [row[3] for row in samples['shelf']]),
              'deep': reconcile(DEEP, 8192, [row[3] for row in samples['deep']])}
    return {'overlap': {'collected_before_fault': {'held': [[32, 96]], 'probe_lo': 96},
                        'collected_after_fault': {'held': [], 'probe_lo': 0},
                        'recast_first_retest': 'later_fault_intact'},
            'handoff': {'from': report['active'], 'active': switched['active'], 'epoch': switched['epoch'],
                        'withheld_probe_lo': 320, 'released_probe_lo': 256, 'reapplied_lo': 0},
            'records': {'faults': 64, 'released_segments': 512},
            'companion': {'requests': len(latencies), 'p99_ms': p99, 'budget_ms': 250,
                          'deep_writes_during_maintenance': deep_during},
            'checks': checks}
