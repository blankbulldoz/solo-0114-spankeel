from collections import Counter

from . import maintenance
from .client import expect
from .identity import digest
from .geometry import gaps


def chain(base, site):
    after, tip, events = 0, 0, []
    while True:
        page = expect(f'{base}/replicas/{site}/events?after={after}&limit=100')
        if not tip:
            tip = page['through']
        batch = [item for item in page['events'] if item['receipt']['sequence'] <= tip]
        events.extend(batch)
        if not batch or batch[-1]['receipt']['sequence'] == tip:
            return events
        after = batch[-1]['receipt']['sequence']


def reconcile(base, capacity, accepted):
    left = chain(base, 'flint')
    right = chain(base, 'mica')
    assert left == right, 'replica histories differ'
    occupied, seen, previous = {}, set(), ''
    receipts = {}
    filed, credited = {}, []
    for sequence, event in enumerate(left, 1):
        result = event['receipt']
        assert result['sequence'] == sequence and event['parent'] == previous
        assert result['request'] not in seen
        previous = event['digest']
        assert previous == digest({k:v for k,v in event.items() if k != 'digest'})
        seen.add(result['request'])
        receipts[result['request']] = result
        upkeep = result.get('maintenance') or {}
        for fault in upkeep.get('faults', []):
            assert fault['fault'] == result['request']
            filed[fault['fault']] = fault
        credited.extend(upkeep.get('releases', []))
        for extent in result['changes']:
            if extent['phase'] in ('expired', 'released'):
                occupied.pop(extent['grip'])
            else:
                assert extent['lo'] % extent['alignment'] == 0
                occupied[extent['grip']] = extent
        list(gaps(sorted(occupied.values(), key=lambda row: row['lo']), capacity))
    for row in accepted:
        assert receipts.get(row['request']) == {k:v for k,v in row.items() if k != 'repeated'}, row
    layout = expect(f'{base}/layout')
    assert list(sorted(occupied.values(), key=lambda row: row['lo'])) == layout['extents']
    isolation = expect(f'{base}/isolation')
    ordered = sorted(filed.values(), key=lambda row: (row['recorded_ms'], row['fault']))
    assert [(row['fault'], row['lo'], row['hi'], row['recorded_ms']) for row in isolation['faults']] == \
           [(row['fault'], row['lo'], row['hi'], row['recorded_ms']) for row in ordered]
    planned = sorted(credited, key=lambda row: (row['retest'], row['fault'], row['lo']))
    assert isolation['releases'] == planned
    _, withheld = maintenance.status(ordered, planned)
    assert isolation['held'] == withheld
    merged = maintenance.union_pairs([(row['lo'], row['hi']) for row in withheld])
    assert layout['isolated'] == [{'lo': lo, 'hi': hi} for lo, hi in merged]
    return {'events': len(left), 'accepted_checked':len(accepted), 'sequence_collisions':0,
            'lost_receipts':0, 'overlapping_extents':0, 'head':previous,
            'faults':len(ordered), 'releases':len(planned),
            'accepted_by_epoch':dict(Counter(row['epoch'] for row in accepted))}
