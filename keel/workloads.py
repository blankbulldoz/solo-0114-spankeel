import time

from .client import expect, token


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
