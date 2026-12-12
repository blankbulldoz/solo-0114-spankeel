"""Drive keel.handoffs rehearsal through a fake HTTP client over the SQLite shim.

The rehearsal module only talks to the system through keel.client.request, so
a small in-process dispatcher replaces urllib while the real business modules,
journal chain and idempotency remain fully exercised.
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

from fakedb import FakeDatabases  # noqa: E402
from keel import client, comparison, db as keel_db, handoff, inspection  # noqa: E402
from keel import mutations, outbox, replay as replay_mod, settings, views  # noqa: E402
from keel import handoffs  # noqa: E402
from keel.errors import Rejected  # noqa: E402

DB_USERS = (keel_db, mutations, views, handoff, inspection, outbox,
            replay_mod, settings, comparison)
SHARED = {}


def _conn():
    from fakedb import FakeConn
    return FakeConn(SHARED['db'])


def _tip(pool):
    from keel import journal
    return journal.tip(_conn(), pool)


def _now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._payload = payload

    def json(self):
        return self._payload


class RehearsalTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDatabases()
        self.fake.open()
        SHARED['db'] = self.fake.shared
        for module in DB_USERS:
            module.databases = self.fake
        self.epoch = {'shelf': 1, 'deep': 1}
        self.active = {'shelf': 'flint', 'deep': 'mica'}
        self.policy = {'shelf': 'address', 'deep': 'address'}
        self.revision = {'shelf': 1, 'deep': 1}
        self.paused = {'shelf': False, 'deep': False}
        self.switch_lag = 0.0

    def tearDown(self):
        for module in DB_USERS:
            module.databases = None

    def state(self, pool):
        return {'pool': pool, 'capacity': 4096 if pool == 'shelf' else 8192,
                'active': self.active[pool], 'epoch': self.epoch[pool],
                'policy': self.policy[pool], 'settings_revision': self.revision[pool],
                'paused': self.paused[pool]}

    def dispatch(self, path, payload):
        # Mirror the real gateway routing for the rehearsal's call surface.
        parts = path.strip('/').split('/')
        _, pool = parts[0], parts[1]
        route = '/'.join(parts[2:])
        try:
            if route == 'reserve':
                result = mutations.write(pool, 'reserve', payload['request'],
                                         {k: v for k, v in payload.items() if k != 'request'})
            elif route == 'shorten':
                result = mutations.write(pool, 'shorten', payload['request'],
                                         {k: v for k, v in payload.items() if k != 'request'})
            elif route == 'claim':
                result = mutations.write(pool, 'claim', payload['request'],
                                         {k: v for k, v in payload.items() if k != 'request'})
            elif route == 'sweep':
                result = mutations.write(pool, 'sweep', payload['request'],
                                         {k: v for k, v in payload.items() if k != 'request'})
            elif route.startswith('grips/'):
                action = route.split('/')[1]
                result = mutations.write(pool, action, payload['request'],
                                         {k: v for k, v in payload.items() if k != 'request'})
            elif route.startswith('layout'):
                alignment = int(route.split('alignment=')[1]) if 'alignment=' in route else 16
                result = views.overview(_conn(), pool,
                                        self.state(pool)['capacity'], alignment)
                result = {**self.state(pool), 'alignment': alignment,
                          'sequence': _tip(pool)['sequence'], **result}
            elif route.startswith('bookings/'):
                request = route.split('/')[1]
                result = views.booking(pool, request)
            elif route.startswith('receipts/'):
                request = route.split('/')[1]
                result = views.receipt(pool, request)
            elif route == 'compare':
                report = comparison.compare(self.state(pool))
                result = report
            elif route == 'switch':
                if self.paused[pool]:
                    raise Rejected('mirror_paused')
                time.sleep(self.switch_lag)
                self.active[pool] = 'mica' if self.active[pool] == 'flint' else 'flint'
                self.epoch[pool] += 1
                result = {'active': self.active[pool], 'epoch': self.epoch[pool],
                          'number': self.epoch[pool], 'occurred': _now()}
            elif route == 'settings':
                self.policy[pool] = payload['policy']
                self.paused[pool] = payload['paused']
                self.revision[pool] += 1
                result = {'revision': self.revision[pool], 'policy': payload['policy'],
                          'paused': payload['paused'], 'number': self.revision[pool],
                          'occurred': _now()}
            else:
                raise AssertionError(f'unrouted rehearsal call: {path}')
            return 200, result
        except Rejected as exc:
            return exc.status, {'error': exc.code, **exc.details}

    def test_full_rehearsal(self):
        def fake_request(path, payload=None):
            return self.dispatch(path, payload)

        from keel import workloads

        def fake_expect(path, payload=None, *, status=200, code=None):
            actual, result = fake_request(path, payload)
            if actual != status or (code and result.get('error') != code):
                raise RuntimeError(f'{path}: expected {status} {code}, got {actual} {result}')
            return result

        patches = [unittest.mock.patch.object(handoffs, 'request', fake_request),
                   unittest.mock.patch.object(client, 'request', fake_request),
                   unittest.mock.patch.object(workloads, 'expect', fake_expect)]
        for patch in patches:
            patch.start()
        try:
            report = handoffs.run()
        finally:
            for patch in patches:
                patch.stop()
        self.assertEqual(report['p99_budget_held'], True)
        self.assertLessEqual(report['paired_drill']['p99_ms'], 250)
        self.assertEqual(report['paired_drill']['pairs'], 32)
        self.assertEqual(report['paired_drill']['distinct_claims'], 32)
        # Both rounds used the same layout; the accepted round kept its promise.
        self.assertEqual(report['rounds']['True']['booked'], [96, 112])
        self.assertTrue(report['rounds']['False']['late_agreement_rejected'])
        # Handoff window: expiry voided the promised tail and it was reused.
        self.assertEqual(report['handoff_window']['voided'], [64, 96])
        self.assertEqual(report['handoff_window']['reused'], [64, 96])
        # Pool was returned to flint and left clean.
        self.assertEqual(self.active['shelf'], 'flint')
        self.assertEqual(views.overview(_conn(), 'shelf', 4096, 16)['extents'], [])
        self.assertEqual(views.overview(_conn(), 'shelf', 4096, 16)['bookings'], [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
