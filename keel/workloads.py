import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event

from .client import expect, request, token, until
from .evidence import reconcile


def reserve(base, owner, length, alignment=1, hold_seconds=30):
    args = {'owner': owner, 'request': token('hold'), 'length': length,
            'alignment': alignment, 'hold_seconds': hold_seconds}
    return args, expect(f'{base}/reserve', args)


def change(base, action, extent, **kwargs):
    body = {'request': token(action), 'owner': extent['owner'], 'grip': extent['grip']}
    return expect(f'{base}/grips/{action}', body, **kwargs)


def setting(base, *, policy=None, paused=None):
    current = expect(f'{base}/layout')
    payload = {'revision': current['settings_revision'], 'policy': policy or current['policy'],
               'paused': current['paused'] if paused is None else paused}
    return expect(f'{base}/settings', payload)


def convergence(base):
    report = expect(f'{base}/compare')
    return report if report['matched'] else None


def lifecycle():
    base = '/pools/shelf'
    initial = expect(f'{base}/layout')
    if initial['extents']:
        raise RuntimeError('lifecycle requires a pool without live extents; use a rehearsal Compose project')
    if initial['policy'] != 'address':
        setting(base, policy='address')
    owner = token('probe')
    _, first = reserve(base, owner, 33)
    _, wide = reserve(base, owner, 64, 64)
    a, b = first['changes'][0], wide['changes'][0]
    layout = expect(f'{base}/layout?alignment=64')
    assert [a['lo'],a['hi'],b['lo'],b['hi']] == [0,33,64,128], layout
    assert any(gap['lo'] == 33 and gap['hi'] == 64 and gap['aligned_room'] == 0 for gap in layout['gaps'])
    matching = {'request': token('bad-owner'), 'owner': 'other', 'grip': b['grip']}
    expect(f'{base}/grips/confirm', matching, status=409, code='wrong_owner')
    change(base, 'confirm', b)
    change(base, 'cancel', b, status=409, code='invalid_phase')
    change(base, 'release', b)
    change(base, 'cancel', a)
    _, expiry = reserve(base, owner, 29, 1, 1)
    expiry_extent = expiry['changes'][0]
    time.sleep(1.05)
    change(base, 'confirm', expiry_extent, status=409, code='hold_elapsed')
    swept = expect(f'{base}/sweep', {'request':token('sweep'), 'limit':1})
    assert [c['grip'] for c in swept['changes']] == [expiry_extent['grip']], swept
    _, reuse = reserve(base, owner, 29)
    assert reuse['changes'][0]['lo'] == expiry_extent['lo']
    assert reuse['changes'][0]['grip'] != expiry_extent['grip']
    change(base, 'cancel', expiry_extent, status=409, code='invalid_phase')
    change(base, 'cancel', reuse['changes'][0])
    return {'first': [a['lo'],a['hi']], 'aligned':[b['lo'],b['hi']], 'blocked_hole':[33,64],
            'raw_free':layout['free'], 'largest_aligned':layout['largest_aligned'],
            'swept':swept['sequence'], 'reuse':reuse['changes'][0]['lo'], 'stale_handle_rejected':True}


def placement():
    base = '/pools/shelf'
    owner = token('fit')
    initial = setting(base, policy='address')
    _, wide = reserve(base, owner, 80)
    _, wall = reserve(base, owner, 16)
    _, narrow = reserve(base, owner, 32)
    _, stop = reserve(base, owner, 32)
    change(base, 'cancel', wide['changes'][0])
    change(base, 'cancel', narrow['changes'][0])
    fragmented = expect(f'{base}/layout?alignment=16')
    _, low = reserve(base, owner, 16, 16)
    new = setting(base, policy='narrow')
    _, best = reserve(base, owner, 16, 16)
    assert low['changes'][0]['lo'] == 0 and best['changes'][0]['lo'] == 96, (low, best)
    expect(f'{base}/settings', {'revision':initial['revision'], 'policy':'address', 'paused':False},
           status=409, code='settings_changed')
    for receipt in (wall, stop, low, best):
        change(base, 'cancel', receipt['changes'][0])
    setting(base, policy='address')
    return {'gaps':fragmented['gaps'], 'address_start':low['changes'][0]['lo'],
            'narrow_start':best['changes'][0]['lo'], 'new_revision':new['revision']}


def relocate(base, action, extent, target=None, *, status=200, code=None):
    payload = {'request': token(f'reloc-{action}'), 'owner': extent['owner'],
               'grip': extent['grip']}
    if target is not None:
        payload['target'] = target
        path = f'{base}/relocations/{action}'
    else:
        path = f'{base}/grips/{action}'
    return expect(path, payload, status=status, code=code)


def timed_request(path, payload):
    started = time.time_ns()
    status, result = request(path, payload)
    return started, time.time_ns(), status, result


def relocation_drill(base):
    """Two-step relocation lineage: double occupancy, contention, switch, stale release."""
    initial = expect(f'{base}/layout')
    if initial['extents']:
        raise RuntimeError('relocation requires a pool without live extents; use a rehearsal Compose project')
    if initial['policy'] != 'address':
        setting(base, policy='address')
    owner = token('mover')
    rival = token('rival')
    source_lo, target_lo = 0, 128
    # 64 对齐的已确认区段
    _, booked = reserve(base, owner, 64, 64)
    source = booked['changes'][0]
    assert [source['lo'], source['hi']] == [source_lo, source_lo + 64], source
    change(base, 'confirm', source)

    # 发起搬运：指定满足条件的目标，两处同时占用
    begin_payload = {'request': token('reloc-begin'), 'owner': owner,
                     'grip': source['grip'], 'target': target_lo}
    begun = expect(f'{base}/relocations/begin', begin_payload)
    moving = begun['changes'][0]
    assert moving['phase'] == 'moving' and [moving['lo'], moving['hi']] == [target_lo, target_lo + 64]
    layout = expect(f'{base}/layout?alignment=64')
    live = {(row['lo'], row['hi']): row['phase'] for row in layout['extents']}
    assert live[(source_lo, source_lo + 64)] == 'committed'
    assert live[(target_lo, target_lo + 64)] == 'moving', live

    # 另一客户端争抢两处地址：无论容量是否耗尽，都不得分到源或目标地址
    contention = {'rejected': 0, 'placed_elsewhere': 0}
    for _ in (source_lo, target_lo):
        body = {'request': token('contend'), 'owner': rival, 'length': 64,
                'alignment': 64, 'hold_seconds': 30}
        status, result = request(f'{base}/reserve', body)
        if status == 200:
            got = result['changes'][0]
            assert got['lo'] not in (source_lo, target_lo), got
            contention['placed_elsewhere'] += 1
            change(base, 'cancel', got)
        else:
            assert result['error'] == 'no_aligned_extent', result
            contention['rejected'] += 1
    assert contention['rejected'] + contention['placed_elsewhere'] == 2

    # 搬运期间原持有标识仍解析到源地址；其他持有人无法操作
    snapshot = expect(f'{base}/layout?alignment=64')
    mine = [row for row in snapshot['extents'] if row['grip'] == source['grip']]
    assert len(mine) == 1 and mine[0]['lo'] == source_lo, snapshot
    expect(f'{base}/grips/release',
           {'request': token('wrong'), 'owner': rival, 'grip': source['grip']},
           status=409, code='wrong_owner')
    # 原持有人在搬运期间也不能确认/取消/归还源占用
    for action in ('confirm', 'release', 'cancel'):
        relocate(base, action, source, status=409, code='relocation_active')

    # 换站前留下一条按源地址归还的请求（待源地址复用后再发）
    stale_release = {'request': token('stale-release'), 'owner': owner,
                     'grip': source['grip'], 'lo': source_lo}

    # 切到候补站，由原持有人确认搬完
    start = expect(f'{base}/layout')
    until(lambda: convergence(base))

    def attempt_switch():
        status, response = request(f'{base}/switch', {'epoch': start['epoch']})
        if status == 200:
            return response
        if status == 409 and response.get('error') == 'replicas_differ':
            return None
        raise RuntimeError(f'unexpected switch response: {status} {response}')

    switched = until(attempt_switch)
    complete_payload = {'request': token('reloc-complete'), 'owner': owner,
                        'grip': source['grip'], 'target': target_lo}
    completed = expect(f'{base}/relocations/complete', complete_payload)
    changes = {(row['grip'], row['phase']): row for row in completed['changes']}
    settled = changes[(source['grip'], 'committed')]
    assert [settled['lo'], settled['hi']] == [target_lo, target_lo + 64], completed

    # 确认后同一持有标识解析到目标，源地址立即可由其他人重新申请
    after = expect(f'{base}/layout?alignment=64')
    current = [row for row in after['extents'] if row['grip'] == source['grip']]
    assert len(current) == 1 and current[0]['lo'] == target_lo, after
    _, reused = reserve(base, rival, 64, 64)
    reuse_extent = reused['changes'][0]
    assert reuse_extent['lo'] == source_lo and reuse_extent['grip'] != source['grip'], reused

    # 源地址复用后，旧的按源地址归还请求应被拒绝且新占用仍在
    status, result = request(f'{base}/grips/release', stale_release)
    assert status == 409 and result['error'] == 'address_mismatch', (status, result)
    rival_row = [row for row in expect(f'{base}/layout')['extents']
                 if row['grip'] == reuse_extent['grip']]
    assert rival_row and rival_row[0]['lo'] == source_lo and rival_row[0]['phase'] == 'held'

    # 完成回执重投保持原结果（同请求号同正文）
    repeated = expect(f'{base}/relocations/complete', complete_payload)
    assert repeated['repeated'] and repeated['sequence'] == completed['sequence']
    change(base, 'cancel', reuse_extent)
    change(base, 'release', settled)
    convergence(base)
    return {'begin': begun['sequence'], 'complete': completed['sequence'],
            'switched_epoch': switched['epoch'], 'stale_release_rejected': True,
            'contention': contention,
            'reused_source': source_lo, 'target': target_lo, 'accepted': [begun, completed]}


def relocation_cancel_drill(base):
    """未完成搬运的取消只归还目标，源占用保持已确认。"""
    owner = token('canceller')
    _, booked = reserve(base, owner, 64, 64)
    source = booked['changes'][0]
    source_lo = source['lo']
    change(base, 'confirm', source)
    free_aligned = [gap['lo'] for gap in expect(f'{base}/layout?alignment=64')['gaps']
                    if gap['aligned_room'] >= 64 and gap['lo'] != source_lo]
    target_lo = free_aligned[0]
    begin_payload = {'request': token('reloc-cancel-begin'), 'owner': owner,
                     'grip': source['grip'], 'target': target_lo}
    begun = expect(f'{base}/relocations/begin', begin_payload)
    assert begun['changes'][0]['phase'] == 'moving'

    # 重复发起被拒（搬运在途）；非 64 对齐目标同样被拒
    relocate(base, 'begin', source, target=target_lo, status=409, code='relocation_active')
    relocate(base, 'begin', source, target=target_lo + 8, status=409, code='invalid_alignment')

    cancel_payload = {'request': token('reloc-cancel'), 'owner': owner,
                      'grip': source['grip'], 'target': target_lo}
    cancelled = expect(f'{base}/relocations/cancel', cancel_payload)
    assert len(cancelled['changes']) == 1
    row = cancelled['changes'][0]
    assert row['phase'] == 'released' and row['lo'] == target_lo, cancelled
    layout = expect(f'{base}/layout?alignment=64')
    remaining = [item for item in layout['extents'] if item['grip'] == source['grip']]
    assert len(remaining) == 1 and remaining[0]['lo'] == source_lo and \
           remaining[0]['phase'] == 'committed', layout
    # 取消回执重投保持原结果；无搬运在途时再取消被拒
    repeated = expect(f'{base}/relocations/cancel', cancel_payload)
    assert repeated['repeated'] and repeated['sequence'] == cancelled['sequence']
    relocate(base, 'cancel', source, target=target_lo, status=409, code='no_active_relocation')
    # 目标地址可立即重新申请
    _, reclaimed = reserve(base, token('reclaim'), 64, 64)
    reclaimed_extent = reclaimed['changes'][0]
    change(base, 'cancel', reclaimed_extent)
    change(base, 'release', source)
    return {'begin': begun['sequence'], 'cancel': cancelled['sequence'],
            'target_released': target_lo, 'source_kept': source_lo,
            'accepted': [begun, cancelled, reclaimed]}


def relocation_traffic(base, stop):
    """并发原申请/归还与搬运，采集有效写入延迟。"""
    owner = token('traffic-mover')
    samples, accepted = [], []
    # 一次性领取一个大的连续暂留区，再释放尾部两个 64 槽：home 重新确认，
    # scratch 保持空闲。连续区保证普通 16 对齐流量只能在该区之前的间隙活动，
    # 搬运的两个地址永远不会被其他客户端抢走
    _, region_receipt = reserve(base, owner, 2048, 64, hold_seconds=60)
    region = region_receipt['changes'][0]
    region_lo, region_hi = region['lo'], region['hi']
    change(base, 'cancel', region)
    _, home_receipt = reserve(base, owner, 64, 64)
    movable = home_receipt['changes'][0]
    change(base, 'confirm', movable)
    home_lo = movable['lo']
    # scratch 取原连续区内、home 之后的第一个 64 槽（保持空闲）
    layout = expect(f'{base}/layout?alignment=64')
    scratch_lo = next(gap['lo'] for gap in layout['gaps']
                      if gap['aligned_room'] >= 64 and region_lo <= gap['lo'] < region_hi
                      and gap['lo'] != home_lo)
    assert home_lo >= region_lo and scratch_lo >= region_lo and home_lo != scratch_lo
    try:
        while not stop.is_set():
            for target in (scratch_lo, home_lo):
                for stage, action in (('begin', 'begin'), ('complete', 'complete')):
                    body = {'request': token(f'traffic-{stage}'), 'owner': owner,
                            'grip': movable['grip'], 'target': target}
                    started, ended, status, result = timed_request(f'{base}/relocations/{action}', body)
                    samples.append((started, ended, status, result))
                    if status != 200:
                        raise RuntimeError(f'relocation {stage} failed: {status} {result}')
                    accepted.append(result)
            stop.wait(0.02)
    finally:
        change(base, 'release', movable)
    return samples, accepted


def traffic_lane(base, worker, stop):
    owner = token(f'rl-writer-{worker}')
    samples, accepted = [], []
    stop.wait(worker * 0.01)
    while not stop.is_set():
        body = {'owner': owner, 'request': token('rl-hold'), 'length': 16,
                'alignment': 16, 'hold_seconds': 30}
        started, ended, status, result = timed_request(f'{base}/reserve', body)
        samples.append((started, ended, status, result))
        if status != 200:
            raise RuntimeError(f'reserve failed: {status} {result}')
        accepted.append(result)
        grip = result['changes'][0]['grip']
        for action in ('confirm', 'release'):
            payload = {'owner': owner, 'request': token(f'rl-{action}'), 'grip': grip}
            started, ended, status, change_result = timed_request(f'{base}/grips/{action}', payload)
            samples.append((started, ended, status, change_result))
            if status != 200:
                raise RuntimeError(f'{action} failed: {status} {change_result}')
            accepted.append(change_result)
        stop.wait(0.05)
    return samples, accepted


def relocation_traffic_drill(base):
    convergence(base)
    stop = Event()
    all_samples, all_accepted = [], []
    with ThreadPoolExecutor(max_workers=4) as workers:
        jobs = [workers.submit(relocation_traffic, base, stop)]
        jobs += [workers.submit(traffic_lane, base, index, stop) for index in range(3)]
        try:
            stop.wait(7)
        finally:
            stop.set()
        for job in jobs:
            samples, accepted = job.result()
            all_samples.extend(samples)
            all_accepted.extend(accepted)
    latencies = sorted((end - started) / 1_000_000 for started, end, _, _ in all_samples)
    p99 = round(latencies[ceil(.99 * len(latencies)) - 1], 2)
    assert p99 <= 250, latencies
    report = until(lambda: convergence(base))
    assert report and report['matched'], report
    check = reconcile(base, 4096, [row for row in all_accepted if not row.get('repeated')])
    assert expect(f'{base}/layout')['extents'] == [], 'relocation drill left live extents'
    return {'effective_writes': len(latencies), 'p99_ms': p99, 'budget_ms': 250,
            'replicas': report['replicas'], 'reconcile': check}


def relocation():
    base = '/pools/shelf'
    lineage = relocation_drill(base)
    cancel_report = relocation_cancel_drill(base)
    concurrent = relocation_traffic_drill(base)
    return {'lineage': lineage, 'cancel': cancel_report, 'concurrent': concurrent}
