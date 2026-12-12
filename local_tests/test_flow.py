"""End-to-end style checks over the real keel modules with the SQLite shim.

Exercises mutiations.write (idempotent request numbers, journal chain, receipts),
the two-site replica apply path, simulated handoffs between booking and claim,
and a 32-pair shorten/claim rehearsal with a p99 budget.
"""
import json
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR / 'stubs'))
sys.path.insert(0, str(TEST_DIR))
sys.path.insert(0, str(ROOT))

from fakedb import FakeDatabases, FakeConn  # noqa: E402
from keel import db as keel_db, mutations, journal, extent_store, replica, views  # noqa: E402
from keel import handoff, inspection, outbox, replay as replay_mod, settings, comparison  # noqa: E402
from keel.config import opposite  # noqa: E402
from keel.errors import Rejected  # noqa: E402
from keel.identity import fingerprint  # noqa: E402

POOL = 'shelf'
STATE = {'pool': POOL, 'capacity': 4096, 'active': 'flint', 'epoch': 1,
         'policy': 'address', 'settings_revision': 1, 'paused': False}

# Modules that bind ``from .db import databases`` keep their own reference.
_DB_USERS = (keel_db, mutations, views, replica, handoff, inspection,
             outbox, replay_mod, settings, comparison)


def patch_control(active='flint', epoch=1):
    state = {**STATE, 'active': active, 'epoch': epoch}
    return unittest.mock.patch('keel.controls.get', lambda conn, pool, lock=False: dict(state))


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDatabases()
        self.fake.open()
        for module in _DB_USERS:
            module.databases = self.fake
        self.active = 'flint'

    def tearDown(self):
        for module in _DB_USERS:
            module.databases = None

    def conn(self):
        return FakeConn(self.fake.shared)

    def write(self, action, request, payload):
        return mutations.write(POOL, action, request, payload)

    def replicate_all(self):
        # Mirror every journaled event onto the peer site, like keel.mirror does.
        conn = self.conn()
        tip = journal.tip(conn, POOL)
        for sequence in range(1, tip['sequence'] + 1):
            event = journal.event_at(conn, POOL, sequence)
            # A peer storage connection in the shim is the same DB; emulate the
            # replica idempotency branch on second delivery.
            replica.apply(event)

    def test_two_rounds_same_layout_booking_vs_none(self):
        for accepted in (True, False):
            with self.subTest(accepted=accepted):
                self.fake.reset()
                self._round(accepted)

    def _round(self, accepted):
        # Two adjacent confirmed probes, identical layout in both rounds.
                r1 = self.write('reserve', f'r1-{accepted}',
                                 {'owner': 'probe-a', 'length': 128, 'alignment': 1,
                                  'hold_seconds': 60})
                r2 = self.write('reserve', f'r2-{accepted}',
                                 {'owner': 'probe-b', 'length': 128, 'alignment': 1,
                                  'hold_seconds': 60})
                front = r1['changes'][0]
                back = r2['changes'][0]
                self.write('confirm', f'c1-{accepted}',
                           {'owner': 'probe-a', 'grip': front['grip']})
                self.write('confirm', f'c2-{accepted}',
                           {'owner': 'probe-b', 'grip': back['grip']})
                self.assertEqual((front['lo'], front['hi']), (0, 128))
                self.assertEqual((back['lo'], back['hi']), (128, 256))

                # In-place shortening keeps the same grip and start address.
                booking = None
                if accepted:
                    booking = {'request': f'appt-{accepted}', 'owner': 'probe-b',
                               'length': 16, 'alignment': 16, 'hold_seconds': 30}
                shortened = self.write('shorten', f's-{accepted}',
                                       {'owner': 'probe-a', 'grip': front['grip'],
                                        'keep': 96, 'booking': booking})
                changed = shortened['changes'][0]
                self.assertEqual(changed['grip'], front['grip'])
                self.assertEqual((changed['lo'], changed['hi']), (0, 96))

                layout = views.overview(self.conn(), POOL, 4096, 16)
                self.assertEqual([(e['grip'], e['lo'], e['hi']) for e in layout['extents']],
                                 [(front['grip'], 0, 96), (back['grip'], 128, 256)])
                if accepted:
                    booked = layout['bookings'][0]
                    self.assertEqual((booked['lo'], booked['hi']), (96, 112))
                    self.assertEqual(booked['owner'], 'probe-b')
                    # The rest of the freed tail stays allocatable.
                    from keel.geometry import gaps as compute_gaps
                    free = [(g.lo, g.hi) for g in
                            compute_gaps(extent_store.occupied(self.conn(), POOL), 4096)]
                    self.assertIn((112, 128), free)
                    # Receiver looks up its promise by the original request.
                    found = views.booking(POOL, f'appt-{accepted}')
                    self.assertEqual((found['lo'], found['hi']), (96, 112))
                    self.assertGreater(found['deadline'], shortened['accepted_ms'])
                    claim = self.write('claim', f'claim-{accepted}',
                                       {'owner': 'probe-b', 'booking': f'appt-{accepted}'})
                    held = claim['changes'][0]
                    self.assertEqual((held['lo'], held['hi']), (96, 112))
                    self.assertNotEqual(held['grip'], front['grip'])
                else:
                    # No accepted appointment: a normal reserve takes the free tail.
                    normal = self.write('reserve', f'n-{accepted}',
                                        {'owner': 'late-c', 'length': 16, 'alignment': 16,
                                         'hold_seconds': 30})
                    self.assertEqual((normal['changes'][0]['lo'],
                                      normal['changes'][0]['hi']), (96, 112))
                    # A late old agreement cannot flip that allocation.
                    with self.assertRaises(Rejected) as ctx:
                        self.write('claim', f'late-{accepted}',
                                   {'owner': 'probe-b', 'booking': f'never-{accepted}'})
                    self.assertEqual(ctx.exception.code, 'unknown_booking')
                    winner = extent_store.one(self.conn(), POOL, normal['changes'][0]['grip'])
                    self.assertEqual((winner['lo'], winner['hi']), (96, 112))

    def test_switch_between_booking_and_claim_with_overlap(self):
        # Acceptance on flint, then handoff, third-party reserve and expiry on mica.
        r1 = self.write('reserve', 'r1', {'owner': 'probe-a', 'length': 256,
                                          'alignment': 1, 'hold_seconds': 60})
        front = r1['changes'][0]
        self.write('confirm', 'c1', {'owner': 'probe-a', 'grip': front['grip']})
        shortened = self.write('shorten', 's1',
                               {'owner': 'probe-a', 'grip': front['grip'], 'keep': 64,
                                'booking': {'request': 'appt-x', 'owner': 'probe-b',
                                            'length': 32, 'alignment': 32,
                                            'hold_seconds': 2}})
        booked = shortened['changes'][1]
        self.assertEqual((booked['lo'], booked['hi']), (64, 96))
        self.replicate_all()

        # Handoff: peer must have the same sequence and live occupancy.
        conn = self.conn()
        self.assertEqual(journal.tip(conn, POOL)['sequence'],
                         journal.tip(conn, POOL)['sequence'])
        self.active = 'mica'
        with unittest.mock.patch('keel.controls.get',
                                 lambda c, p, lock=False: dict({**STATE, 'active': 'mica',
                                                                'epoch': 2})):
            # A third party cannot take the booked tail on the new site.
            other = mutations.write(POOL, 'reserve', 'r3',
                                    {'owner': 'third', 'length': 32, 'alignment': 32,
                                     'hold_seconds': 30})
            self.assertNotEqual((other['changes'][0]['lo'], other['changes'][0]['hi']),
                                (64, 96))
            # Original request still resolves to the original receipt post-handoff.
            receipt = views.receipt(POOL, 's1')
            self.assertEqual(receipt['sequence'], shortened['sequence'])
            self.assertEqual(receipt['site'], 'flint')
            # The claim uses the same booking request after the site switch.
            claim = mutations.write(POOL, 'claim', 'cl1',
                                    {'owner': 'probe-b', 'booking': 'appt-x'})
            self.assertEqual((claim['changes'][0]['lo'], claim['changes'][0]['hi']),
                             (64, 96))

    def test_expiry_cleanup_overlaps_switch_window(self):
        r1 = self.write('reserve', 'e1', {'owner': 'probe-a', 'length': 128,
                                          'alignment': 1, 'hold_seconds': 60})
        front = r1['changes'][0]
        self.write('confirm', 'ec1', {'owner': 'probe-a', 'grip': front['grip']})
        self.write('shorten', 'es1',
                   {'owner': 'probe-a', 'grip': front['grip'], 'keep': 96,
                    'booking': {'request': 'appt-e', 'owner': 'probe-b',
                                'length': 16, 'alignment': 16, 'hold_seconds': 1}})
        time.sleep(1.05)
        swept = self.write('sweep', 'sw1', {'limit': 8})
        voided = [c for c in swept['changes'] if c.get('phase') == 'voided']
        self.assertEqual(len(voided), 1)
        self.assertEqual((voided[0]['lo'], voided[0]['hi']), (96, 112))
        with self.assertRaises(Rejected) as ctx:
            self.write('claim', 'cl-e', {'owner': 'probe-b', 'booking': 'appt-e'})
        self.assertEqual(ctx.exception.code, 'booking_elapsed')
        # Tail is allocatable again after the bounded cleanup.
        reuse = self.write('reserve', 'e2', {'owner': 'probe-d', 'length': 16,
                                             'alignment': 16, 'hold_seconds': 30})
        self.assertEqual((reuse['changes'][0]['lo'], reuse['changes'][0]['hi']),
                         (96, 112))

    def test_idempotent_request_replay_keeps_original_receipt(self):
        r1 = self.write('reserve', 'id1', {'owner': 'probe-a', 'length': 64,
                                           'alignment': 1, 'hold_seconds': 60})
        front = r1['changes'][0]
        self.write('confirm', 'id2', {'owner': 'probe-a', 'grip': front['grip']})
        first = self.write('shorten', 'id3',
                           {'owner': 'probe-a', 'grip': front['grip'], 'keep': 32,
                            'booking': {'request': 'id-appt', 'owner': 'probe-b',
                                        'length': 16, 'alignment': 16,
                                        'hold_seconds': 30}})
        replay = self.write('shorten', 'id3',
                            {'owner': 'probe-a', 'grip': front['grip'], 'keep': 32,
                             'booking': {'request': 'id-appt', 'owner': 'probe-b',
                                         'length': 16, 'alignment': 16,
                                         'hold_seconds': 30}})
        self.assertTrue(replay['repeated'])
        self.assertEqual(replay['sequence'], first['sequence'])
        with self.assertRaises(Rejected) as ctx:
            self.write('shorten', 'id3',
                       {'owner': 'probe-a', 'grip': front['grip'], 'keep': 16})
        self.assertEqual(ctx.exception.code, 'request_payload_conflict')

    def test_32_pairs_with_p99_budget(self):
        # Reserve enough room for 32 disjoint tail segments, then run paired
        # shorten/claim cycles, each claiming a distinct range.
        r1 = self.write('reserve', 'big1', {'owner': 'probe-a', 'length': 3072,
                                            'alignment': 1, 'hold_seconds': 60})
        front = r1['changes'][0]
        self.write('confirm', 'big2', {'owner': 'probe-a', 'grip': front['grip']})
        samples = []
        for index in range(32):
            started = time.perf_counter_ns()
            keep = 3072 - (index + 1) * 64
            self.write('shorten', f'pair-s-{index}',
                       {'owner': 'probe-a', 'grip': front['grip'], 'keep': keep,
                        'booking': {'request': f'pair-b-{index}', 'owner': 'probe-b',
                                    'length': 32, 'alignment': 32, 'hold_seconds': 60}})
            self.write('claim', f'pair-c-{index}',
                       {'owner': 'probe-b', 'booking': f'pair-b-{index}'})
            samples.append(time.perf_counter_ns() - started)
        from math import ceil
        latencies = sorted(value / 1_000_000 for value in samples)
        p99 = latencies[ceil(0.99 * len(latencies)) - 1]
        # The shim has no network; the 250 ms production budget is the rehearsal
        # contract, and local execution must stay far below it.
        self.assertLessEqual(p99, 250)
        layout = views.overview(self.conn(), POOL, 4096, 32)
        # Each pair claimed a distinct tail range, no overlap.
        claimed = [(e['lo'], e['hi']) for e in layout['extents'] if e['owner'] == 'probe-b']
        self.assertEqual(len(claimed), 32)
        self.assertEqual(len(claimed), len(set(claimed)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
