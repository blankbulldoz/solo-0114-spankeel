from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import ceil
from threading import Event
import time

from .client import expect, request, token, until
from .evidence import reconcile
from .workloads import convergence as converge, reserve, setting

PROBES = [{'length': length, 'alignment': 16} for length in (33, 17, 64, 11, 29, 23, 48, 80)]


def lane(pool, worker, stop):
    base = f'/pools/{pool}'
    owner = token(f'writer-{worker}')
    samples = []
    cycle = {'number': 0}

    def send(route, fields, label):
        args = {**fields, 'owner': owner, 'request': token(label)}
        started = time.time_ns()
        status, result = request(f'{base}/{route}', args)
        ended = time.time_ns()
        samples.append((started, ended, status, result))
        if status == 409 and result.get('error') == 'no_group_extent' and label == 'group':
            return None
        if status != 200 or result.get('repeated'):
            raise RuntimeError(f'unexpected first response: {status} {result}')
        return result

    def band():
        # A whole probe group, kept clear of both pools' steady reserve traffic.
        taken = send('group', {'probes': PROBES, 'alignment': 16, 'keep_length': 112,
                               'hold_seconds': 30}, 'group')
        if not taken:
            return
        for extent in taken['changes']:
            send('grips/confirm', {'grip': extent['grip']}, 'commit')
        for extent in taken['changes']:
            send('grips/release', {'grip': extent['grip']}, 'drop')

    # Stagger clients so a switch can land inside an active request window.
    stop.wait(worker * 0.013)
    interval = 0.105 if pool == "shelf" else 0.008
    while not stop.is_set():
        cycle['number'] += 1
        if pool == 'shelf' and worker == 0 and (cycle['number'] == 1 or cycle['number'] % 5 == 0):
            band()
        held = send('reserve', {'length':11+worker,'alignment':16,'hold_seconds':30}, 'hold')
        grip = held['changes'][0]['grip']
        send('grips/confirm', {'grip':grip}, 'commit')
        send('grips/release', {'grip':grip}, 'drop')
        stop.wait(interval)
    return samples


def maybe_switch(base, epoch):
    started = time.time_ns()
    status, response = request(f'{base}/switch', {'epoch':epoch})
    if status == 200:
        return {**response, 'client_start_ns':started, 'client_end_ns':time.time_ns()}
    if status == 409 and response.get('error') == 'replicas_differ':
        return None
    raise RuntimeError(f'unexpected switch response: {status} {response}')


def occur(response):
    return int(datetime.fromisoformat(response['occurred']).timestamp()*1_000_000_000)


def windows(samples, marker):
    return {'finished_before':sum(end < marker for start,end,_,_ in samples),
            'started_after':sum(start > marker for start,end,_,_ in samples),
            'in_flight':sum(start <= marker <= end for start,end,_,_ in samples)}


def run():
    base = '/pools/shelf'
    start = expect(f'{base}/layout')
    first = until(lambda: converge(base))
    previous_site = start['active']
    _, marker = reserve(base, 'marker', 17, 16)
    until(lambda: converge(base))
    paused = setting(base, paused=True)
    stop = Event()
    with ThreadPoolExecutor(max_workers=6) as workers:
        jobs = [(pool, workers.submit(lane, pool, index, stop)) for pool,index in
                [('shelf',0),('shelf',1),('shelf',2),('shelf',3),('deep',4),('deep',5)]]
        try:
            until(lambda: expect(f'{base}/layout')['sequence'] >= first['replicas'][previous_site]['sequence']+12)
            expect(f'{base}/switch', {'epoch':start['epoch']}, status=409, code='mirror_paused')
            mismatch = expect(f'{base}/compare')
            assert not mismatch['matched'] and 'sequence' in mismatch['differences'], mismatch
            resumed = setting(base, policy='narrow', paused=False)
            switched = until(lambda: maybe_switch(base, start['epoch']))
            time.sleep(0.75)
        finally:
            stop.set()
        samples = {pool:[row for target,job in jobs if target == pool for row in job.result()]
                   for pool in ('shelf','deep')}
    assert switched['active'] != previous_site
    assert any(row[3]['epoch'] == start['epoch'] for row in samples['shelf'])
    assert any(row[3]['epoch'] == switched['epoch'] for row in samples['shelf'])
    expect(f'{base}/switch', {'epoch':start['epoch']}, status=409, code='epoch_changed')
    current = until(lambda: converge(base))
    until(lambda: converge('/pools/deep'))
    expect(f'{base}/replay', {'sequence':marker['sequence']})
    def acknowledged():
        result = expect(f'{base}/compare')
        return result if sum(s['replays'] for s in result['replicas'].values()) > sum(s['replays'] for s in current['replicas'].values()) else None
    replayed = until(acknowledged)
    assert replayed['matched']
    receipt = expect(f'{base}/receipts/{marker["request"]}')
    assert receipt['site'] == previous_site
    args = {'owner':'marker','request':marker['request'],'length':17,'alignment':16,'hold_seconds':30}
    repeated = expect(f'{base}/reserve', args)
    assert repeated['repeated'] and repeated['sequence'] == marker['sequence']
    expect(f'{base}/reserve', {**args,'length':18}, status=409, code='request_payload_conflict')
    extent = marker['changes'][0]
    expect(f'{base}/grips/cancel', {'owner':extent['owner'],'request':token('marker-done'),'grip':extent['grip']})
    until(lambda: converge(base))
    checks = {pool:reconcile(f'/pools/{pool}', capacity, [row[3] for row in samples[pool]])
              for pool,capacity in [('shelf',4096),('deep',8192)]}
    all_samples = samples['shelf'] + samples['deep']
    latencies = sorted((end-start)/1_000_000 for start,end,_,_ in all_samples)
    p99 = round(latencies[ceil(.99*len(latencies))-1],2)
    assert p99 <= 250, latencies
    cross = {pool:windows(rows, occur(switched)) for pool,rows in samples.items()}
    for pool, rows in samples.items():
        cross[pool]['overlapped_request'] = sum(
            start <= switched['client_end_ns'] and switched['client_start_ns'] <= end
            for start, end, _, _ in rows)
    assert all(value['finished_before'] and value['started_after'] for value in cross.values()), cross
    assert sum(value['overlapped_request'] for value in cross.values()), cross
    reload_windows = {pool:windows(rows, occur(resumed)) for pool,rows in samples.items()}
    assert all(value['finished_before'] and value['started_after'] for value in reload_windows.values())
    shelf = [row[3] for row in samples['shelf']]
    assert any(row['policy_revision'] == paused['revision'] for row in shelf)
    assert any(row['policy_revision'] == resumed['revision'] for row in shelf)
    grouped = [row for row in shelf if row.get('action') == 'group' and row.get('group')]
    assert grouped, 'no whole group completed under traffic'
    assert all(row['group']['members'] == len(row['changes']) == 8 for row in grouped)
    assert all(row['group']['kept'] is None or row['group']['kept'][0] % 16 == 0 for row in grouped)
    moved = [row for row in shelf if row.get('action') == 'group' and row.get('group')
             and row['epoch'] == start['epoch']]
    assert moved, 'no whole group closed before handoff'
    for result in moved[:3]:
        receipt = expect(f'{base}/receipts/{result["request"]}')
        assert receipt == {key: value for key, value in result.items() if key != 'repeated'}
    return {'requests':len(latencies),'unexpected_first_failures':0,'p99_ms':p99,'budget_ms':250,
            'groups':len(grouped),'group_receipts_checked':len(moved[:3]),
            'group_epochs':sorted({row['epoch'] for row in grouped}),
            'switch':switched,'paused_at':paused['occurred'],'resumed_at':resumed['occurred'],
            'at_switch':cross,'at_reload':reload_windows,
            'lag_while_paused':mismatch['replicas'],'after_replay':replayed['replicas'], 'checks':checks}
