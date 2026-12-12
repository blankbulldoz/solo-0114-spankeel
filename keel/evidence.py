from collections import Counter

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
    occupied, bookings, seen, previous = {}, {}, set(), ''
    receipts = {}
    for sequence, event in enumerate(left, 1):
        result = event['receipt']
        assert result['sequence'] == sequence and event['parent'] == previous
        assert result['request'] not in seen
        previous = event['digest']
        assert previous == digest({k:v for k,v in event.items() if k != 'digest'})
        seen.add(result['request'])
        receipts[result['request']] = result
        for extent in result['changes']:
            if 'booking_id' in extent:
                if extent['phase'] == 'booked':
                    bookings[extent['booking_id']] = extent
                else:
                    bookings.pop(extent['booking_id'], None)
                continue
            if extent['phase'] in ('expired', 'released'):
                occupied.pop(extent['grip'])
            else:
                assert extent['lo'] % extent['alignment'] == 0
                occupied[extent['grip']] = extent
        # Re-derive the booking-protected tail ranges exactly as the active store does.
        blocked = sorted([*occupied.values(), *bookings.values()], key=lambda row: row['lo'])
        list(gaps(blocked, capacity))
    for row in accepted:
        assert receipts.get(row['request']) == {k:v for k,v in row.items() if k != 'repeated'}, row
    layout = expect(f'{base}/layout')
    assert list(sorted(occupied.values(), key=lambda row: row['lo'])) == layout['extents']
    assert sorted(bookings.values(), key=lambda row: row['lo']) == layout['bookings']
    return {'events': len(left), 'accepted_checked':len(accepted), 'sequence_collisions':0,
            'lost_receipts':0, 'overlapping_extents':0, 'head':previous,
            'accepted_by_epoch':dict(Counter(row['epoch'] for row in accepted))}
