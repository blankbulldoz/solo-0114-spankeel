"""Replay every journaled event from scratch and reconcile against live state.

Mirrors keel.evidence.reconcile's fold logic for both extents and bookings,
proving the replica chain alone reconstructs the same active layout.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR / 'stubs'))
sys.path.insert(0, str(TEST_DIR))
sys.path.insert(0, str(ROOT))

from fakedb import FakeDatabases, FakeConn  # noqa: E402
from keel import db as keel_db, mutations, journal, views  # noqa: E402
from keel.geometry import gaps  # noqa: E402
from keel.identity import digest  # noqa: E402

POOL = 'shelf'
STATE = {'pool': POOL, 'capacity': 4096, 'active': 'flint', 'epoch': 1,
         'policy': 'address', 'settings_revision': 1}


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDatabases()
        self.fake.open()
        keel_db.databases = self.fake
        mutations.databases = self.fake
        views.databases = self.fake

    def tearDown(self):
        keel_db.databases = None
        mutations.databases = None
        views.databases = None

    def test_chain_replay_reconstructs_bookings_and_extents(self):
        # Build a history exercising every new change shape.
        r1 = mutations.write(POOL, 'reserve', 'r1', {'owner': 'a', 'length': 256, 'alignment': 1,
                                          'hold_seconds': 60})
        grip = r1['changes'][0]['grip']
        mutations.write(POOL, 'confirm', 'c1', {'owner': 'a', 'grip': grip})
        mutations.write(POOL, 'shorten', 's1', {'owner': 'a', 'grip': grip, 'keep': 128,
                                     'booking': {'request': 'b1', 'owner': 'b', 'length': 32,
                                                 'alignment': 32, 'hold_seconds': 60}})
        mutations.write(POOL, 'claim', 'cl1', {'owner': 'b', 'booking': 'b1'})
        # A second booking that will expire and get voided.
        mutations.write(POOL, 'shorten', 's2', {'owner': 'a', 'grip': grip, 'keep': 96,
                                     'booking': {'request': 'b2', 'owner': 'c', 'length': 16,
                                                 'alignment': 16, 'hold_seconds': 1}})

        conn = FakeConn(self.fake.shared)
        tip = journal.tip(conn, POOL)
        events = [journal.event_at(conn, POOL, seq) for seq in range(1, tip['sequence'] + 1)]

        # Fold the event chain exactly like evidence.reconcile.
        occupied, bookings, previous = {}, {}, ''
        for seq, event in enumerate(events, 1):
            self.assertEqual(event['receipt']['sequence'], seq)
            self.assertEqual(event['parent'], previous)
            self.assertEqual(event['digest'],
                             digest({k: v for k, v in event.items() if k != 'digest'}))
            previous = event['digest']
            for change in event['receipt']['changes']:
                if 'booking_id' in change:
                    if change['phase'] == 'booked':
                        bookings[change['booking_id']] = change
                    else:
                        bookings.pop(change['booking_id'], None)
                elif change['phase'] in ('released', 'expired'):
                    occupied.pop(change['grip'], None)
                else:
                    occupied[change['grip']] = change
            list(gaps(sorted([*occupied.values(), *bookings.values()],
                             key=lambda row: row['lo']), STATE['capacity']))

        # Expire the second booking through the bounded sweep.
        import time
        time.sleep(1.05)
        swept = mutations.write(POOL, 'sweep', 'sw1', {'limit': 16})
        self.assertTrue(any(c.get('phase') == 'voided' for c in swept['changes']))

        # Re-fold including the sweep event.
        conn = FakeConn(self.fake.shared)
        tip = journal.tip(conn, POOL)
        events = [journal.event_at(conn, POOL, seq) for seq in range(1, tip['sequence'] + 1)]
        occupied, bookings = {}, {}
        for event in events:
            for change in event['receipt']['changes']:
                if 'booking_id' in change:
                    if change['phase'] == 'booked':
                        bookings[change['booking_id']] = change
                    else:
                        bookings.pop(change['booking_id'], None)
                elif change['phase'] in ('released', 'expired'):
                    occupied.pop(change['grip'], None)
                else:
                    occupied[change['grip']] = change

        layout = views.overview(FakeConn(self.fake.shared), POOL, 4096, 16)
        self.assertEqual(sorted(occupied.values(), key=lambda row: row['lo']),
                         layout['extents'])
        self.assertEqual(sorted(bookings.values(), key=lambda row: row['lo']),
                         layout['bookings'])
        # Only the claimed booking's history remains live; the voided one is gone.
        live_bookings = layout['bookings']
        self.assertEqual([b['request'] for b in live_bookings], [])
        claimed = [e for e in layout['extents'] if e['owner'] == 'b']
        self.assertEqual([(e['lo'], e['hi']) for e in claimed], [(128, 160)])


if __name__ == '__main__':
    unittest.main(verbosity=2)
