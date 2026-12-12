from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import ceil
from threading import Event
import time

from .client import expect, request, token, until
from .evidence import reconcile
from .workloads import convergence as converge, reserve, setting


def lane(pool, worker, stop):
    base = f'/pools/{pool}'
    owner = token(f'writer-{worker}')
    samples = []

    def send(route, fields, label):
        args = {**fields, 'owner':owner, 'request':token(label)}
        started = time.time_ns()
        status, result = request(f'{base}/{route}', args)
        ended = time.time_ns()
        samples.append((started, ended, status, result))
        if status != 200 or result.get('repeated'):
            raise RuntimeError(f'unexpected first response: {status} {result}')
        return result

    # Stagger clients so a switch can land inside an active request window.
    stop.wait(worker * 0.013)
    interval = 0.105 if pool == "shelf" else 0.008
    while not stop.is_set():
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
    # An on-time confirmation taken before the handoff, later queried by its request.
    _, original = reserve(base, 'original', 23, 16)
    original_extent = original['changes'][0]
    original_confirm = token('confirm')
    expect(f'{base}/grips/confirm', {'request': original_confirm, 'owner': original_extent['owner'],
                                     'grip': original_extent['grip']})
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
            # 64 holds taken on the outgoing site expire as one batch across the handoff.
            era_started = time.time_ns()
            bulk = [reserve(base, 'bulk', 8, 1, 1)[1] for _ in range(64)]
            bulk_elapsed = time.monotonic() + 1.1
            switched = until(lambda: maybe_switch(base, start['epoch']))
            wait = bulk_elapsed - time.monotonic()
            if wait > 0:
                stop.wait(wait)
            sweep_request = token('sweep')
            swept = expect(f'{base}/sweep', {'request': sweep_request, 'limit': 64})
            assert {row['grip'] for row in swept['changes']} == {held['changes'][0]['grip'] for held in bulk}
            assert all(held['epoch'] == start['epoch'] for held in bulk)
            assert swept['epoch'] == switched['epoch']
            # A probe that started work while disconnected confirms late on the new site.
            _, late = reserve(base, 'latecomer', 9, 1, 1)
            late_extent = late['changes'][0]
            stop.wait(1.05)
            late_confirm = token('confirm')
            confirmed = expect(f'{base}/grips/confirm', {'request': late_confirm,
                                                         'owner': late_extent['owner'],
                                                         'grip': late_extent['grip'],
                                                         'work_token': late_extent['work_token']})
            assert confirmed['changes'][0]['confirmed_late'] and confirmed['epoch'] == switched['epoch']
            era_ended = time.time_ns()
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
    # The original confirmation and the later late-confirmation both answer by request.
    first_confirm = expect(f'{base}/receipts/{original_confirm}')
    assert first_confirm['site'] == previous_site and first_confirm['action'] == 'confirm'
    later_confirm = expect(f'{base}/receipts/{late_confirm}')
    assert later_confirm['site'] == switched['active'] and later_confirm['changes'][0]['confirmed_late']
    swept_receipt = expect(f'{base}/receipts/{sweep_request}')
    assert len(swept_receipt['changes']) == 64
    args = {'owner':'marker','request':marker['request'],'length':17,'alignment':16,'hold_seconds':30}
    repeated = expect(f'{base}/reserve', args)
    assert repeated['repeated'] and repeated['sequence'] == marker['sequence']
    expect(f'{base}/reserve', {**args,'length':18}, status=409, code='request_payload_conflict')
    extent = marker['changes'][0]
    expect(f'{base}/grips/cancel', {'owner':extent['owner'],'request':token('marker-done'),'grip':extent['grip']})
    for committed in (original_extent, late_extent):
        expect(f'{base}/grips/release', {'owner':committed['owner'],'request':token('release'),
                                         'grip':committed['grip']})
    until(lambda: converge(base))
    checks = {pool:reconcile(f'/pools/{pool}', capacity, [row[3] for row in samples[pool]])
              for pool,capacity in [('shelf',4096),('deep',8192)]}
    all_samples = samples['shelf'] + samples['deep']
    latencies = sorted((end-start)/1_000_000 for start,end,_,_ in all_samples)
    p99 = round(latencies[ceil(.99*len(latencies))-1],2)
    assert p99 <= 250, latencies
    era = sorted((end-start)/1_000_000 for start,end,_,_ in all_samples
                 if end >= era_started and start <= era_ended)
    assert era, 'no write traffic accompanied the expiry batch'
    era_p99 = round(era[ceil(.99*len(era))-1],2)
    assert era_p99 <= 250, era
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
    return {'requests':len(latencies),'unexpected_first_failures':0,'p99_ms':p99,'budget_ms':250,
            'switch':switched,'paused_at':paused['occurred'],'resumed_at':resumed['occurred'],
            'at_switch':cross,'at_reload':reload_windows,
            'expiry_batch':{'expired':len(swept['changes']),'sweep_epoch':swept['epoch'],
                            'late_confirm_sequence':confirmed['sequence'],'era_p99_ms':era_p99},
            'lag_while_paused':mismatch['replicas'],'after_replay':replayed['replicas'], 'checks':checks}

