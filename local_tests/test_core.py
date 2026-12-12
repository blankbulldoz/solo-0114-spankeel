import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR / 'stubs'))
sys.path.insert(0, str(TEST_DIR))
sys.path.insert(0, str(ROOT))

from fakedb import FakeDatabases  # noqa: E402
from keel import extent_store, lease, booking_store, journal  # noqa: E402
from keel.errors import Rejected  # noqa: E402
from keel.geometry import gaps  # noqa: E402


POOL = 'shelf'
STATE = {'pool': POOL, 'capacity': 4096, 'active': 'flint', 'epoch': 1,
         'policy': 'address', 'settings_revision': 1}


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDatabases()
        self.db.open()
        self.conn = self.db.shared

    def tearDown(self):
        self.db.close()

    def connect(self):
        from fakedb import FakeConn
        return FakeConn(self.conn)

    def put(self, conn, changes):
        extent_store.apply(conn, POOL, changes)

    def committed(self, conn, owner, lo, hi, alignment=1, deadline=10_000_000):
        extent = {'grip': f'g-{owner}-{lo}', 'owner': owner, 'lo': lo, 'hi': hi,
                  'alignment': alignment, 'deadline': deadline, 'phase': 'committed'}
        self.put(conn, [extent])
        return extent

    # --- round one: neighbor accepted the appointment ---------------------
    def test_shorten_keeps_start_and_grip_with_accepted_booking(self):
        conn = self.connect()
        front = self.committed(conn, 'probe-a', 0, 128, alignment=1)
        back = self.committed(conn, 'probe-b', 128, 256, alignment=1)
        now = 5_000
        payload = {'grip': front['grip'], 'owner': 'probe-a', 'keep': 96,
                   'booking': {'request': 'appt-1', 'owner': 'probe-b', 'length': 16,
                               'alignment': 16, 'hold_seconds': 30}}
        changes = lease.shorten(conn, STATE, payload, now)
        self.put(conn, changes)

        shortened, booking = changes
        self.assertEqual(shortened['grip'], front['grip'])
        self.assertEqual(shortened['lo'], 0)
        self.assertEqual(shortened['hi'], 96)
        self.assertEqual(shortened['phase'], 'committed')
        self.assertEqual((booking['lo'], booking['hi']), (96, 112))
        self.assertEqual(booking['owner'], 'probe-b')
        self.assertEqual(booking['deadline'], now + 30_000)
        self.assertEqual(booking['phase'], 'booked')

        # Layout: live extents retain both starts; booked tail stays occupied.
        live = extent_store.live(conn, POOL)
        self.assertEqual([(e['grip'], e['lo'], e['hi']) for e in live],
                         [(front['grip'], 0, 96), (back['grip'], 128, 256)])
        occupied = extent_store.occupied(conn, POOL)
        free = [(g.lo, g.hi) for g in gaps(occupied, STATE['capacity'])]
        self.assertEqual(free[0], (112, 128))  # unbooked part of freed tail
        self.assertTrue(all(lo >= 256 for lo, hi in free[1:]))

        # Receiver looks up the appointment by the original request.
        found = booking_store.by_request(conn, POOL, 'appt-1')
        self.assertEqual((found['lo'], found['hi'], found['deadline']),
                         (96, 112, now + 30_000))

        # Receiver claims the promised address within the deadline: new grip, same range.
        claim_changes = lease.claim(conn, STATE,
                                    {'booking': 'appt-1', 'owner': 'probe-b'}, now + 1_000)
        self.put(conn, claim_changes)
        held, settled = claim_changes
        self.assertEqual((held['lo'], held['hi']), (96, 112))
        self.assertEqual(held['phase'], 'held')
        self.assertEqual(held['grip'], settled['grip'])
        self.assertEqual(settled['phase'], 'claimed')
        self.assertNotEqual(held['grip'], front['grip'])
        # Old grip still owns only the shortened front.
        again = extent_store.one(conn, POOL, front['grip'])
        self.assertEqual((again['lo'], again['hi']), (0, 96))

    # --- round two: no accepted appointment --------------------------------
    def test_shorten_without_booking_frees_tail_for_normal_reserve(self):
        conn = self.connect()
        front = self.committed(conn, 'probe-a', 0, 128)
        self.committed(conn, 'probe-b', 128, 256)
        changes = lease.shorten(conn, STATE,
                                {'grip': front['grip'], 'owner': 'probe-a', 'keep': 96}, 5_000)
        self.put(conn, changes)
        self.assertEqual(len(changes), 1)
        free = [(g.lo, g.hi) for g in gaps(extent_store.occupied(conn, POOL), 4096)]
        self.assertEqual(free[0], (96, 128))

        # A normal reserve lands in the freed tail and cannot be flipped later.
        reserved = lease.reserve(conn, STATE,
                                 {'owner': 'late-c', 'length': 16, 'alignment': 16,
                                  'hold_seconds': 30}, 6_000)
        self.put(conn, reserved)
        self.assertEqual((reserved[0]['lo'], reserved[0]['hi']), (96, 112))

        # A late "old agreement" referencing a request that was never accepted is unknown.
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'never-existed', 'owner': 'probe-b'}, 6_500)
        self.assertEqual(ctx.exception.code, 'unknown_booking')

        # A claim for an unrelated booking cannot steal the already-reserved address.
        payload = {'grip': front['grip'], 'owner': 'probe-a', 'keep': 64,
                   'booking': {'request': 'appt-late', 'owner': 'probe-b', 'length': 16,
                               'alignment': 16, 'hold_seconds': 30}}
        more = lease.shorten(conn, STATE, payload, 7_000)
        self.put(conn, more)
        booked = next(c for c in more if 'booking_id' in c)
        self.assertEqual((booked['lo'], booked['hi']), (64, 80))
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'appt-late', 'owner': 'intruder'}, 7_100)
        self.assertEqual(ctx.exception.code, 'wrong_owner')
        # The normal reservation is untouched.
        winner = extent_store.one(conn, POOL, reserved[0]['grip'])
        self.assertEqual((winner['lo'], winner['hi']), (96, 112))

    def test_booking_blocks_reserve_until_claim_or_expiry(self):
        conn = self.connect()
        front = self.committed(conn, 'probe-a', 0, 128)
        payload = {'grip': front['grip'], 'owner': 'probe-a', 'keep': 96,
                   'booking': {'request': 'appt-2', 'owner': 'probe-b', 'length': 16,
                               'alignment': 16, 'hold_seconds': 2}}
        changes = lease.shorten(conn, STATE, payload, 1_000)
        self.put(conn, changes)
        # 96..112 blocked, free gap is 112..128 -> a 16-aligned 16-unit request skips it.
        reserved = lease.reserve(conn, STATE,
                                 {'owner': 'other', 'length': 16, 'alignment': 16,
                                  'hold_seconds': 30}, 1_500)
        self.put(conn, reserved)
        self.assertNotEqual(reserved[0]['lo'], 96)

        # Expired booking is voided by the bounded sweep; the tail becomes allocatable.
        swept = lease.expire(conn, POOL, 10, now=4_000)
        self.put(conn, swept)
        self.assertEqual([c['phase'] for c in swept if 'booking_id' in c], ['voided'])
        after = lease.reserve(conn, STATE,
                              {'owner': 'other2', 'length': 16, 'alignment': 16,
                               'hold_seconds': 30}, 4_100)
        self.assertEqual((after[0]['lo'], after[0]['hi']), (96, 112))

        # Claim after deadline is refused.
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'appt-2', 'owner': 'probe-b'}, 4_200)
        self.assertEqual(ctx.exception.code, 'booking_elapsed')

    def test_shorten_validations(self):
        conn = self.connect()
        held = {'grip': 'g-held', 'owner': 'probe-a', 'lo': 0, 'hi': 128,
                'alignment': 1, 'deadline': 9_999, 'phase': 'held'}
        self.put(conn, [held])
        committed = self.committed(conn, 'probe-a', 256, 384)
        with self.assertRaises(Rejected) as ctx:
            lease.shorten(conn, STATE, {'grip': held['grip'], 'owner': 'probe-a', 'keep': 64}, 1)
        self.assertEqual(ctx.exception.code, 'invalid_phase')
        with self.assertRaises(Rejected) as ctx:
            lease.shorten(conn, STATE, {'grip': committed['grip'], 'owner': 'probe-a',
                                        'keep': 128}, 1)
        self.assertEqual(ctx.exception.code, 'invalid_keep_length')
        with self.assertRaises(Rejected) as ctx:
            lease.shorten(conn, STATE, {'grip': committed['grip'], 'owner': 'x',
                                        'keep': 64}, 1)
        self.assertEqual(ctx.exception.code, 'wrong_owner')
        # Booking must fit inside the freed tail.
        with self.assertRaises(Rejected) as ctx:
            lease.shorten(conn, STATE,
                          {'grip': committed['grip'], 'owner': 'probe-a', 'keep': 64,
                           'booking': {'request': 'big', 'owner': 'probe-b', 'length': 200,
                                       'alignment': 16, 'hold_seconds': 5}}, 1)
        self.assertEqual(ctx.exception.code, 'booking_outside_tail')

    def test_claim_guards(self):
        conn = self.connect()
        front = self.committed(conn, 'probe-a', 0, 128)
        payload = {'grip': front['grip'], 'owner': 'probe-a', 'keep': 96,
                   'booking': {'request': 'appt-3', 'owner': 'probe-b', 'length': 16,
                               'alignment': 16, 'hold_seconds': 10}}
        self.put(conn, lease.shorten(conn, STATE, payload, 1_000))
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'appt-3', 'owner': 'someone-else'}, 1_100)
        self.assertEqual(ctx.exception.code, 'wrong_owner')
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'missing', 'owner': 'probe-b'}, 1_100)
        self.assertEqual(ctx.exception.code, 'unknown_booking')
        # Claim once; second attempt sees a terminal phase.
        first = lease.claim(conn, STATE, {'booking': 'appt-3', 'owner': 'probe-b'}, 1_200)
        self.put(conn, first)
        with self.assertRaises(Rejected) as ctx:
            lease.claim(conn, STATE, {'booking': 'appt-3', 'owner': 'probe-b'}, 1_300)
        self.assertEqual(ctx.exception.code, 'invalid_phase')

    def test_journal_events_round_trip_through_json(self):
        conn = self.connect()
        front = self.committed(conn, 'probe-a', 0, 128)
        previous = journal.tip(conn, POOL, lock=True)
        payload = {'grip': front['grip'], 'owner': 'probe-a', 'keep': 96,
                   'booking': {'request': 'appt-4', 'owner': 'probe-b', 'length': 16,
                               'alignment': 16, 'hold_seconds': 10}}
        changes = lease.shorten(conn, STATE, payload, 2_000)
        event = journal.make(STATE, previous, 'shorten-req', 'fp', 'shorten', changes, 2_000)
        # The replica path rebuilds rows from JSONB payloads.
        rebuilt = json.loads(json.dumps(event))
        self.assertEqual(rebuilt, event)
        from psycopg.types.json import Jsonb
        journal.append(conn, {**event, 'body': Jsonb(event)}, replica=False)
        saved = journal.by_request(conn, POOL, 'shorten-req')
        self.assertEqual(saved['body']['receipt']['changes'], changes)


if __name__ == '__main__':
    unittest.main(verbosity=2)
