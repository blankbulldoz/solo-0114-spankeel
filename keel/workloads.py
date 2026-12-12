import time
from concurrent.futures import ThreadPoolExecutor

from .client import expect, token, until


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


def send_group(base, request, owner, probes, *, alignment=16, keep_length=0, preferred_lo=None):
    args = {'owner': owner, 'request': request, 'probes': probes, 'alignment': alignment,
            'hold_seconds': 30, 'keep_length': keep_length, 'preferred_lo': preferred_lo}
    return args, expect(f'{base}/group', args)


def group(base, owner, probes, *, alignment=16, keep_length=0, preferred_lo=None):
    return send_group(base, token('group'), owner, probes, alignment=alignment,
                      keep_length=keep_length, preferred_lo=preferred_lo)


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

PROBES = [{'length': length, 'alignment': 16} for length in (33, 17, 64, 11, 29, 23, 48, 80)]
LONG = 112
BLOCK = 128
BASELINE = {'kept': [16, LONG, 96, 64, 64, 96, 48, 96, 96, 96, 80, 80, 64, 80, 80, 64,
                     96, 64, 80, 64, 80, 96, 96, 64, 80, 80, 64, 80, 96, 80, 96, 96],
            # Same total free, one fragment moved: no 112-unit run survives anywhere.
            'scattered': [32, 96, 96, 64, 64, 96, 48, 96, 96, 96, 80, 80, 64, 80, 80, 64,
                          96, 64, 80, 64, 80, 96, 96, 64, 80, 80, 64, 80, 96, 80, 96, 96]}


def blank(base):
    layout = expect(f'{base}/layout')
    if layout['extents']:
        raise RuntimeError('group workload requires a pool without live extents; use a rehearsal Compose project')
    return layout


def clear(base):
    for row in expect(f'{base}/layout')['extents']:
        change(base, 'release', row)
        until(lambda: convergence(base))


def baseline(base, owner, variant):
    for length in BASELINE[variant]:
        _, held = reserve(base, owner, length, BLOCK, 120)
        change(base, 'confirm', held['changes'][0])
    layout = expect(f'{base}/layout')
    assert len(layout['gaps']) >= 32, len(layout['gaps'])
    return layout


def per_probe(base, owner):
    """What walking the group one probe at a time under the live policy seats."""
    held = []
    try:
        for length in (33, 17, 64, 11, 29, 23, 48, 80):
            _, receipt = reserve(base, owner, length, 16, 30)
            change(base, 'confirm', receipt['changes'][0])
            held.append(receipt['changes'][0])
        return {'seated': len(held), 'complete': True}
    except RuntimeError as error:
        return {'seated': len(held), 'complete': False, 'stopped': str(error)}
    finally:
        for extent in held:
            change(base, 'release', extent)


def taken_members(lot, earlier):
    return sorted(extent['lo'] for extent in lot['changes']) == sorted(
        member['lo'] for member in earlier['group']['members'])


def forecast_run(base, preferred_lo):
    return expect(f'{base}/forecast', {'probes': PROBES, 'alignment': 16,
                                       'keep_length': LONG, 'preferred_lo': preferred_lo})


def group_workload():
    base = '/pools/shelf'
    owner = token('crew')
    blank(base)
    setting(base, policy='address')
    rounds = {}
    for variant in ('kept', 'scattered'):
        blank(base)
        layout = baseline(base, owner, variant)
        assert len(layout['gaps']) >= 32, (variant, len(layout['gaps']))
        interpretation = per_probe(base, owner)
        before = len(expect(f'{base}/layout')['extents'])
        oversized = PROBES + [{'length': 400, 'alignment': 16}]
        expect(f'{base}/group', {'owner': owner, 'request': token('half'), 'probes': oversized,
                                 'alignment': 16, 'hold_seconds': 30, 'keep_length': LONG},
               status=409, code='no_group_extent')
        assert len(expect(f'{base}/layout')['extents']) == before, 'half a group landed'
        earlier = expect(f'{base}/forecast', {'probes': PROBES, 'alignment': 16, 'keep_length': LONG})
        keep = earlier['forecast']
        lot, witness = live_group(base, owner, keep, token('group'))
        assert len(lot['changes']) == 8, (variant, lot['changes'])
        assert taken_members(lot, earlier), (variant, lot['changes'], earlier['group'])
        assert lot['group']['kept'] == earlier['group']['kept'], (variant, lot['group'])
        for extent in lot['changes']:
            change(base, 'confirm', extent)
        after = forecast_run(base, keep['lo'] if keep['survives'] else None)
        if variant == 'kept':
            assert not interpretation['complete'], interpretation
            assert keep['survives'] and lot['group']['kept'] == [keep['lo'], keep['hi']]
            assert after['forecast'] == {**keep, 'survives': True, 'aligned': True,
                                         'inside_one_gap': True}, after
        else:
            assert not keep['survives'] and lot['group']['kept'] is None, (keep, lot['group'])
            assert not after['windows'] and not after['forecast']['survives'], after
        _, repeat = send_group(base, lot['request'], owner, PROBES, keep_length=LONG,
                               preferred_lo=lot['group']['preferred_lo'])
        assert repeat['repeated'] and repeat['sequence'] == lot['sequence']
        expect(f'{base}/group', {'owner': owner, 'request': lot['request'], 'probes': PROBES,
                                 'alignment': 16, 'hold_seconds': 30, 'keep_length': LONG + 8,
                                 'preferred_lo': lot['group']['preferred_lo']},
               status=409, code='request_payload_conflict')
        assert expect(f'{base}/receipts/{lot["request"]}')['group'] == lot['group']
        for extent in lot['changes']:
            change(base, 'cancel', extent, status=409, code='invalid_phase')
            change(base, 'release', extent)
        until(lambda: convergence(base))
        grips = {extent['grip'] for extent in lot['changes']}
        assert not [row for row in expect(f'{base}/layout')['extents'] if row['grip'] in grips], \
            'group grips left live'
        clear(base)
        assert not expect(f'{base}/layout')['extents'], 'pool not drained between rounds'
        rounds[variant] = {'free': layout['free'], 'gaps': len(layout['gaps']),
                           'per_probe': interpretation, 'concurrent': witness,
                           'sequence': lot['sequence'], 'kept': lot['group']['kept'],
                           'members': [[extent['lo'], extent['hi']] for extent in lot['changes']],
                           'next_shift': after['forecast'], 'windows': len(after['windows'])}
    assert rounds['kept']['free'] == rounds['scattered']['free']
    return {'rounds': rounds}


def companion(base, owner):
    """A same-pool write that stays clear of the candidate run, and a deep-pool cycle."""
    def shelf():
        seats = []
        for _ in range(3):
            _, held = reserve(base, owner, 16, 16, 30)
            seats.append(held['changes'][0]['lo'])
            change(base, 'confirm', held['changes'][0])
            change(base, 'release', held['changes'][0])
        return seats

    def deep():
        count = 0
        for _ in range(5):
            _, held = reserve('/pools/deep', owner, 20, 16, 30)
            change('/pools/deep', 'confirm', held['changes'][0])
            change('/pools/deep', 'release', held['changes'][0])
            count += 1
        return count

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(shelf), pool.submit(deep)]
        return [job.result() for job in jobs]


def live_group(base, owner, keep, request):
    """Take the group while a same-pool side write and deep-pool traffic both run."""
    with ThreadPoolExecutor(max_workers=1) as side:
        job = side.submit(companion, base, owner)
        _, lot = send_group(base, request, owner, PROBES, alignment=16, keep_length=LONG,
                            preferred_lo=keep['lo'] if keep['survives'] else None)
        report = job.result()
    assert len(report[0]) == 3 and report[1] >= 5, report
    return lot, {'shelf_writes': len(report[0]), 'deep_writes': report[1]}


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
