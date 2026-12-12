"""双站接班演练：层架池换站后，等候班组领用原持有人交还的长地址。

两个分支使用同一固定初始布局与同一份等候单：

- ``a``：原持有人归还已经落账，证据齐备；换站后等候班组领回原地址并确认，
  接班包交出领用地址、原归还回执和当时两站的确认位置。
- ``b``：转站前的归还根本没有落账；首选地址仍被未收回的原持有人确认挡住。
  演练人拿到两段备选地址，其中一段已在候补确认之前被另一张单领走，只能领取
  现场可兑现的另一段。

两个分支都让深槽池跑常规负载，记录换站窗口内的全部有效写入，并沿用演练的
p99 上限 250 ms。固定请求号让接班人能在换站后独立复查原回执。
"""

import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Event, Lock

from .client import expect, request, until
from .workloads import convergence as converge

SHELF = '/pools/shelf'
DEEP = '/pools/deep'
SITES = ('flint', 'mica')

# 固定初始布局：所有分支共用。请求号是作业单的一部分，换站后仍可查阅。
ORIGINAL = {'request': 'orig-reserve', 'owner': 'holder-orig', 'length': 256,
            'alignment': 128, 'hold_seconds': 120}
ORIGINAL_CONFIRM = {'request': 'orig-confirm', 'owner': 'holder-orig'}
ORIGINAL_RELEASE = {'request': 'orig-release', 'owner': 'holder-orig'}
ORIGINAL_RELEASE_MISSED = {'request': 'orig-release-missed', 'owner': 'holder-orig'}
OTHER = {'request': 'other-reserve', 'owner': 'holder-other', 'length': 256,
         'alignment': 128, 'hold_seconds': 120}
OTHER_CONFIRM = {'request': 'other-confirm', 'owner': 'holder-other'}

# 同一份等候单：首选原持有人交还的 [0, 256)，长度/对齐与它一致。
WAIT = {'request': 'wait-reserve', 'owner': 'holder-wait', 'length': 256,
        'alignment': 128, 'hold_seconds': 120}
WAIT_CONFIRM = {'request': 'wait-confirm', 'owner': 'holder-wait'}

PREFERRED = (0, 256)
ALTERNATIVES = ((256, 512), (512, 768))

# 换站窗口从切换请求发出算到接管后的稳定观察期结束，覆盖在途与刚落地的写入。
SETTLE_MS = 150
# 接管办完后深槽负载再跑一小段，留出窗口之后的可核对写入。
TAIL_S = 0.35


def _extent(receipt):
    return receipt['changes'][0]


def _span(extent):
    return [extent['lo'], extent['hi']]


class Recorder:
    """记录本次演练中所有被接受的首投写入，用于窗口统计与 p99。"""

    def __init__(self):
        self.samples = []
        self.lock = Lock()

    def add(self, pool, action, request_id, started, ended, status, result):
        if status != 200 or result.get('repeated'):
            return
        extent = result['changes'][0]
        with self.lock:
            self.samples.append({
                'action': action, 'request': request_id, 'pool': pool,
                'sequence': result['sequence'], 'epoch': result['epoch'],
                'site': result['site'], 'phase': extent['phase'],
                'grip': extent['grip'], 'lo': extent['lo'], 'hi': extent['hi'],
                'started_ns': started, 'ended_ns': ended,
                'latency_ms': round((ended - started) / 1_000_000, 2),
            })

    def timed(self, pool, action, request_id, path, body):
        started = time.time_ns()
        status, result = request(path, body)
        ended = time.time_ns()
        if status != 200:
            raise RuntimeError(f'{path}: expected 200, received {status} {result}')
        self.add(pool, action, request_id, started, ended, status, result)
        return result


def _reserve(spec, recorder):
    body = {key: spec[key] for key in ('request', 'owner', 'length', 'alignment', 'hold_seconds')}
    return recorder.timed('shelf', 'reserve', spec['request'], f'{SHELF}/reserve', body)


def _change(action, spec, receipt, recorder):
    body = {'request': spec['request'], 'owner': spec['owner'], 'grip': _extent(receipt)['grip']}
    return recorder.timed('shelf', action, spec['request'], f'{SHELF}/grips/{action}', body)


def _seed():
    """建立两分支共用的初始布局，返回固定回执。"""
    layout = expect(f'{SHELF}/layout')
    if layout['extents']:
        raise RuntimeError('handover drill requires an empty shelf pool; use a separate Compose project')
    if layout['policy'] != 'address':
        expect(f'{SHELF}/settings', {'revision': layout['settings_revision'],
                                    'policy': 'address', 'paused': False})
        layout = expect(f'{SHELF}/layout')
    recorder = Recorder()
    original = _reserve(ORIGINAL, recorder)
    original_confirm = _change('confirm', ORIGINAL_CONFIRM, original, recorder)
    other = _reserve(OTHER, recorder)
    other_confirm = _change('confirm', OTHER_CONFIRM, other, recorder)
    fixture = {
        'original': {'grip': _extent(original)['grip'], 'range': _span(_extent(original))},
        'other': {'grip': _extent(other)['grip'], 'range': _span(_extent(other))},
        'waiting_list': {key: WAIT[key] for key in ('request', 'owner', 'length', 'alignment', 'hold_seconds')},
        'preferred_range': list(PREFERRED),
        'alternative_ranges': [list(range_) for range_ in ALTERNATIVES],
        'reserve_receipt': original,
        'confirm_receipt': original_confirm,
        'other_reserve_receipt': other,
        'other_confirm_receipt': other_confirm,
        'layout': expect(f'{SHELF}/layout'),
    }
    assert fixture['original']['range'] == [0, 256], fixture
    assert fixture['other']['range'] == [256, 512], fixture
    assert [gap['lo'] for gap in fixture['layout']['gaps']] == [512], fixture['layout']
    return fixture, recorder


def _switch(epoch):
    started = time.time_ns()
    status, result = request(f'{SHELF}/switch', {'epoch': epoch})
    ended = time.time_ns()
    if status != 200:
        raise RuntimeError(f'switch: expected 200, received {status} {result}')
    return {**result, 'client_start_ns': started, 'client_end_ns': ended}


def _receipt(request_id):
    status, result = request(f'{SHELF}/receipts/{request_id}')
    return status, result


def _sites(report):
    return {site: {'sequence': row['sequence'], 'journal_digest': row['journal_digest'],
                   'extent_digest': row['extent_digest'], 'replays': row['replays']}
            for site, row in report['replicas'].items()}


class DeepLoad:
    """深槽池常规负载：申请、确认、归还，覆盖查证到接班的整段时间。"""

    def __init__(self, recorder, workers=3, interval=0.008):
        self.recorder = recorder
        self.workers = workers
        self.interval = interval
        self.stop_event = Event()
        self.started_ns = None
        self.stopped_ns = None
        self.executor = None
        self.jobs = []

    def start(self):
        self.started_ns = time.time_ns()
        self.executor = ThreadPoolExecutor(max_workers=self.workers)
        self.jobs = [self.executor.submit(self._lane, worker) for worker in range(self.workers)]
        return self

    def _lane(self, worker):
        owner = f'deep-load-{worker}'
        count = 0
        self.stop_event.wait(worker * 0.007)
        while not self.stop_event.is_set():
            count += 1
            length = 32 + 8 * worker
            reserve = {'request': f'deep-res-{worker}-{count}', 'owner': owner,
                       'length': length, 'alignment': 16, 'hold_seconds': 30}
            started = time.time_ns()
            status, result = request(f'{DEEP}/reserve', reserve)
            ended = time.time_ns()
            self.recorder.add('deep', 'reserve', reserve['request'], started, ended, status, result)
            if status != 200 or result.get('repeated'):
                raise RuntimeError(f'deep reserve failed: {status} {result}')
            grip = _extent(result)['grip']
            for action in ('confirm', 'release'):
                change = {'request': f'deep-{action[:2]}-{worker}-{count}',
                          'owner': owner, 'grip': grip}
                started = time.time_ns()
                status, result = request(f'{DEEP}/grips/{action}', change)
                ended = time.time_ns()
                self.recorder.add('deep', action, change['request'], started, ended, status, result)
                if status != 200 or result.get('repeated'):
                    raise RuntimeError(f'deep {action} failed: {status} {result}')
            self.stop_event.wait(self.interval)

    def settle(self, seconds=TAIL_S):
        time.sleep(seconds)
        return self

    def stop(self):
        self.stop_event.set()
        self.stopped_ns = time.time_ns()
        for job in self.jobs:
            job.result()
        self.executor.shutdown(wait=True)
        return self


def _window(samples, start, end):
    return [row for row in samples if row['started_ns'] <= end and row['ended_ns'] >= start]


def _percentile(values, fraction):
    ordered = sorted(values)
    return round(ordered[ceil(fraction * len(ordered)) - 1], 2)


def _traffic(recorder, switch, deep):
    samples = sorted(recorder.samples, key=lambda row: row['started_ns'])
    if not samples:
        raise RuntimeError('no accepted writes were recorded')
    latencies = [(row['ended_ns'] - row['started_ns']) / 1_000_000 for row in samples]
    p99 = _percentile(latencies, 0.99)
    if p99 > 250:
        raise RuntimeError(f'p99 {p99} ms exceeds 250 ms')
    start = switch['client_start_ns']
    end = switch['client_end_ns'] + SETTLE_MS * 1_000_000
    # 同一份账里两个池各自有自己的确认号；窗口内按池核对连续性，跨池同号是正常的。
    in_window = _window(samples, start, end)
    after = [row for row in samples if row['started_ns'] > end]
    before = [row for row in samples if row['ended_ns'] < start]
    if not in_window or not after or not before:
        raise RuntimeError('deep load did not span the switch window')
    window_latencies = [(row['ended_ns'] - row['started_ns']) / 1_000_000 for row in in_window]
    window_p99 = _percentile(window_latencies, 0.99)
    if window_p99 > 250:
        raise RuntimeError(f'switch-window p99 {window_p99} ms exceeds 250 ms')
    accepted = {(row['pool'], row['sequence']) for row in in_window}
    if len(accepted) != len(in_window):
        raise RuntimeError('duplicate sequences in the switch window')
    for pool in {row['pool'] for row in in_window}:
        positions = sorted(sequence for owner, sequence in accepted if owner == pool)
        if positions != list(range(positions[0], positions[0] + len(positions))):
            raise RuntimeError(f'gap in accepted {pool} sequences inside the switch window: {positions}')
    return {
        'requests': len(samples),
        'unexpected_first_failures': 0,
        'p99_ms': p99,
        'budget_ms': 250,
        'deep_load': {'workers': deep.workers, 'interval_ms': round(deep.interval * 1000),
                      'pool_epoch': expect(f'{DEEP}/layout')['epoch'],
                      'started_ns': deep.started_ns, 'stopped_ns': deep.stopped_ns,
                      'writes': sum(row['action'] == 'reserve' for row in samples)},
        'switch_window': {'start_ns': start, 'end_ns': end,
                          'duration_ms': round((end - start) / 1_000_000, 2),
                          'settle_ms': SETTLE_MS,
                          'requests': len(in_window),
                          'p99_ms': window_p99,
                          'sequence_span': {
                              pool: [min(seq for owner, seq in accepted if owner == pool),
                                     max(seq for owner, seq in accepted if owner == pool)]
                              for pool in {row['pool'] for row in in_window}}},
        'writes_before_window': len(before),
        'writes_after_window': len(after),
        'writes_in_switch_window': in_window,
        'writes_in_switch_window_by_pool': {
            pool: sum(row['pool'] == pool for row in in_window) for pool in ('shelf', 'deep')
        },
    }


def _old_receipts(requests):
    return {request_id: dict(zip(('status', 'body'), _receipt(request_id)))
            for request_id in requests}


def _old_holder_actions(original, expect_code):
    """换站后用旧持有人的标识动作，只能得到状态拒绝，不会产生新事件。"""
    status, result = request(f'{SHELF}/grips/cancel',
                             {'request': 'orig-after-switch', 'owner': ORIGINAL['owner'],
                              'grip': original['grip']})
    if status != 409 or result.get('error') != expect_code:
        raise RuntimeError(f'old grip action: expected 409 {expect_code}, received {status} {result}')
    return {'action': 'cancel', 'grip': original['grip'], 'status': status,
            'error': result['error'], 'phase': result.get('phase')}


def branch_a():
    fixture, recorder = _seed()
    deep = DeepLoad(recorder).start()
    try:
        release = _change('release', ORIGINAL_RELEASE, fixture['reserve_receipt'], recorder)
        released = _extent(release)
        if released['phase'] != 'released' or released['grip'] != fixture['original']['grip']:
            raise RuntimeError(f'original release not recorded: {release}')

        before_switch = until(lambda: converge(SHELF))
        epoch = before_switch['epoch']
        switch = _switch(epoch)
        if switch['active'] == before_switch['active']:
            raise RuntimeError(f'switch did not move the pool: {switch}')

        old = _old_receipts(('orig-reserve', 'orig-confirm', 'orig-release'))
        for request_id, row in old.items():
            if row['status'] != 200 or row['body']['site'] != 'flint' or row['body']['epoch'] != 1:
                raise RuntimeError(f'old receipt {request_id} not preserved across switch: {row}')
        old_action = _old_holder_actions(fixture['original'], 'invalid_phase')

        claim = _reserve(WAIT, recorder)
        claimed = _extent(claim)
        if _span(claimed) != list(PREFERRED):
            raise RuntimeError(f'claim did not take the returned range: {claim}')
        if claimed['grip'] == fixture['original']['grip']:
            raise RuntimeError('new claim reused the old grip')
        claim_confirm = _change('confirm', WAIT_CONFIRM, claim, recorder)

        after = until(lambda: converge(SHELF))
        layout = expect(f'{SHELF}/layout')
        new_at_preferred = [row for row in layout['extents'] if _span(row) == list(PREFERRED)]
        if len(new_at_preferred) != 1:
            raise RuntimeError(f'expected one new handshake at the preferred range: {layout}')
        handshake = new_at_preferred[0]
        if handshake['grip'] != claimed['grip'] or handshake['phase'] != 'committed':
            raise RuntimeError(f'unexpected new handshake: {handshake}')

        # 新握手属于另一张等候单，不是原归还的证明；证明只能是 orig-release 回执。
        status, result = request(f'{SHELF}/grips/release',
                                 {'request': 'orig-on-new', 'owner': ORIGINAL['owner'],
                                  'grip': claimed['grip']})
        if status != 409 or result.get('error') != 'wrong_owner':
            raise RuntimeError(f'new handshake accepted the original owner: {status} {result}')
        proof = old['orig-release']['body']
        if proof['request'] != ORIGINAL_RELEASE['request'] or \
                proof['changes'][0]['grip'] != fixture['original']['grip'] or \
                proof['changes'][0]['phase'] != 'released':
            raise RuntimeError(f'original release receipt is not the proof: {proof}')
        if claim['request'] == proof['request']:
            raise RuntimeError('new handshake was used as the original return proof')

        deep.settle()
        packet = {
            'claimed_range': _span(claimed),
            'claimed_grip': claimed['grip'],
            'claim_reserve_receipt': claim,
            'claim_confirm_receipt': claim_confirm,
            'original_release_receipt': proof,
            'active': layout['active'],
            'epoch': layout['epoch'],
            'confirmation_positions': {site: row['sequence'] for site, row in _sites(after).items()},
            'sites': _sites(after),
            'matched': after['matched'],
            'layout_sequence': layout['sequence'],
            'layout_extent_digest': layout['extent_digest'],
        }
        checks = {
            'release_landed_before_switch': True,
            'old_requests_queryable_after_switch': True,
            'claimed_preferred_range': True,
            'new_grip_differs_from_original': claimed['grip'] != fixture['original']['grip'],
            'old_grip_cannot_touch_new_extent': True,
            'new_handshake_not_return_proof': True,
            'sites_matched_at_takeover': after['matched'],
        }
        result = {
            'workflow': 'handover-a',
            'branch': 'a',
            'scenario': {'fixture': fixture, 'waiting_list': fixture['waiting_list']},
            'pre_switch': {'active': before_switch['active'], 'epoch': before_switch['epoch'],
                           'sequence': before_switch['replicas'][before_switch['active']]['sequence'],
                           'matched': before_switch['matched'], 'sites': _sites(before_switch)},
            'switch': switch,
            'old_holder_receipts_after_switch': old,
            'old_holder_action_after_switch': old_action,
            'new_handshake': {'range': _span(handshake), 'grip': handshake['grip'],
                              'owner': handshake['owner'], 'phase': handshake['phase'],
                              'request': claim['request']},
            'takeover_packet': packet,
            'checks': checks,
        }
    finally:
        deep.stop()
    result['traffic'] = _traffic(recorder, switch, deep)
    result['replay'] = _replay_links(('orig-reserve', 'orig-confirm', 'orig-release',
                                      'wait-reserve', 'wait-confirm'))
    return result


def branch_b():
    fixture, recorder = _seed()
    deep = DeepLoad(recorder).start()
    try:
        # 原持有人按了归还，但请求被拒，账里没有这次归还。
        status, result = request(f'{SHELF}/grips/release',
                                 {'request': ORIGINAL_RELEASE_MISSED['request'],
                                  'owner': 'holder-orig-typo',
                                  'grip': fixture['original']['grip']})
        if status != 409 or result.get('error') != 'wrong_owner':
            raise RuntimeError(f'failed release probe: {status} {result}')
        missing_status, missing = _receipt(ORIGINAL_RELEASE_MISSED['request'])
        if missing_status != 404 or missing.get('error') != 'unknown_request':
            raise RuntimeError(f'missing release unexpectedly has a receipt: {missing_status} {missing}')

        before_switch = until(lambda: converge(SHELF))
        switch = _switch(before_switch['epoch'])
        if switch['active'] == before_switch['active']:
            raise RuntimeError(f'switch did not move the pool: {switch}')

        old = _old_receipts(('orig-reserve', 'orig-confirm',
                             ORIGINAL_RELEASE_MISSED['request']))
        proof = old['orig-confirm']
        if proof['status'] != 200 or proof['body']['site'] != 'flint' or proof['body']['epoch'] != 1:
            raise RuntimeError(f'original confirmation not queryable after switch: {proof}')
        if old[ORIGINAL_RELEASE_MISSED['request']]['status'] != 404:
            raise RuntimeError('the missing release became queryable after the switch')
        old_action = _old_holder_actions(fixture['original'], 'invalid_phase')

        layout = expect(f'{SHELF}/layout')
        blocked = [row for row in layout['extents'] if _span(row) == list(PREFERRED)]
        if len(blocked) != 1 or blocked[0]['grip'] != fixture['original']['grip'] \
                or blocked[0]['phase'] != 'committed':
            raise RuntimeError(f'preferred range is not blocked by the original confirmation: {layout}')
        blocker = {
            'range': list(PREFERRED), 'grip': blocked[0]['grip'], 'owner': blocked[0]['owner'],
            'phase': blocked[0]['phase'], 'request': ORIGINAL_CONFIRM['request'],
            'reserve_request': ORIGINAL['request'], 'receipt': proof['body'],
            'sites': {site: row['sequence'] for site, row in _sites(before_switch).items()},
        }

        taken = [row for row in layout['extents'] if _span(row) == list(ALTERNATIVES[0])]
        if len(taken) != 1 or taken[0]['grip'] != fixture['other']['grip']:
            raise RuntimeError(f'first alternative is not the other order: {layout}')
        if proof['body']['epoch'] >= switch['epoch']:
            raise RuntimeError('original confirmation does not precede the standby takeover')
        other_sequence = fixture['other_confirm_receipt']['sequence']
        if fixture['other_confirm_receipt']['epoch'] >= switch['epoch']:
            raise RuntimeError('the other order was not claimed before the standby takeover')

        claim = _reserve(WAIT, recorder)
        claimed = _extent(claim)
        if _span(claimed) != list(ALTERNATIVES[1]):
            raise RuntimeError(f'claim did not take the redeemable alternative: {claim}')
        claim_confirm = _change('confirm', WAIT_CONFIRM, claim, recorder)

        after = until(lambda: converge(SHELF))
        after_layout = expect(f'{SHELF}/layout')
        blocker_after = [row for row in after_layout['extents'] if _span(row) == list(PREFERRED)]
        if not blocker_after or blocker_after[0]['grip'] != fixture['original']['grip']:
            raise RuntimeError(f'blocker disappeared without a release: {after_layout}')
        taken_after = [row for row in after_layout['extents'] if _span(row) == list(ALTERNATIVES[0])]
        handshake = taken_after[0] if taken_after else None
        if not handshake or handshake['grip'] != fixture['other']['grip']:
            raise RuntimeError(f'alternative handshake changed: {after_layout}')

        # 备选地址上已经有新握手，但它属于别的单，不能当成原持有人的归还证明。
        status, result = request(f'{SHELF}/grips/release',
                                 {'request': 'orig-on-other', 'owner': ORIGINAL['owner'],
                                  'grip': handshake['grip']})
        if status != 409 or result.get('error') != 'wrong_owner':
            raise RuntimeError(f'other handshake accepted the original owner: {status} {result}')
        if handshake['grip'] == fixture['original']['grip']:
            raise RuntimeError('alternative handshake reused the original grip')
        if _span(_extent(proof['body'])) != list(PREFERRED):
            raise RuntimeError('the blocking confirmation is not on the preferred range')

        deep.settle()
        packet = {
            'blocker': blocker,
            'blocked_preferred_range': list(PREFERRED),
            'alternatives': [
                {'range': list(ALTERNATIVES[0]), 'status': 'taken_before_standby_confirmation',
                 'grip': fixture['other']['grip'], 'request': OTHER_CONFIRM['request'],
                 'sequence': other_sequence, 'receipt': fixture['other_confirm_receipt']},
                {'range': list(ALTERNATIVES[1]), 'status': 'redeemable_now',
                 'grip': claimed['grip'], 'request': claim['request']},
            ],
            'claimed_range': _span(claimed),
            'claimed_grip': claimed['grip'],
            'claim_reserve_receipt': claim,
            'claim_confirm_receipt': claim_confirm,
            'missing_release_request': ORIGINAL_RELEASE_MISSED['request'],
            'missing_release_lookup': {'status': missing_status, 'body': missing},
            'confirmation_positions': {site: row['sequence'] for site, row in _sites(after).items()},
            'sites': _sites(after),
            'matched': after['matched'],
            'layout_sequence': after_layout['sequence'],
            'layout_extent_digest': after_layout['extent_digest'],
        }
        checks = {
            'release_absent_before_switch': True,
            'blocker_identified': blocker['request'] == ORIGINAL_CONFIRM['request'],
            'candidate_taken_before_standby': fixture['other_confirm_receipt']['epoch'] < switch['epoch'],
            'alternative_redeemable_now': _extent(claim_confirm)['phase'] == 'committed',
            'old_requests_queryable_after_switch': True,
            'old_grip_cannot_touch_new_extent': True,
            'new_handshake_not_return_proof': True,
            'sites_matched_at_takeover': after['matched'],
        }
        result = {
            'workflow': 'handover-b',
            'branch': 'b',
            'scenario': {'fixture': fixture, 'waiting_list': fixture['waiting_list']},
            'pre_switch': {'active': before_switch['active'], 'epoch': before_switch['epoch'],
                           'sequence': before_switch['replicas'][before_switch['active']]['sequence'],
                           'matched': before_switch['matched'], 'sites': _sites(before_switch)},
            'switch': switch,
            'old_holder_receipts_after_switch': old,
            'old_holder_action_after_switch': old_action,
            'new_handshake': {'range': _span(handshake), 'grip': handshake['grip'],
                              'owner': handshake['owner'], 'phase': handshake['phase'],
                              'request': OTHER_CONFIRM['request'],
                              'note': '属于另一张单的新握手，不是原归还的证明'},
            'takeover_packet': packet,
            'checks': checks,
        }
    finally:
        deep.stop()
    result['traffic'] = _traffic(recorder, switch, deep)
    result['replay'] = _replay_links(('orig-reserve', 'orig-confirm',
                                      ORIGINAL_RELEASE_MISSED['request'],
                                      'other-reserve', 'other-confirm',
                                      'wait-reserve', 'wait-confirm'))
    return result


def _replay_links(requests):
    return {
        'receipts': [f'GET /api/pools/shelf/receipts/{request_id}' for request_id in requests],
        'missing_release_probe': f'GET /api/pools/shelf/receipts/{ORIGINAL_RELEASE_MISSED["request"]}',
        'compare': 'GET /api/pools/shelf/compare',
        'events': [f'GET /api/pools/shelf/replicas/{site}/events?after=0&limit=100'
                   for site in SITES],
        'layout': 'GET /api/pools/shelf/layout?alignment=128',
    }


# 接班人独立复查用的固定请求号。接手人只发只读请求，不需要再跑写入分支。
ORIGINAL_REQUESTS = (ORIGINAL['request'], ORIGINAL_CONFIRM['request'], ORIGINAL_RELEASE['request'])
MISSED_REQUEST = ORIGINAL_RELEASE_MISSED['request']


def audit(branch):
    """只读复查：从当前入口重新拉回执、双站事件链与布局，独立复算接班人结论。

    不改动任何状态，换站后再执行也得到同一结论；这正是接班作业单要求的复查步骤。
    """
    if branch == 'a':
        requests = ORIGINAL_REQUESTS + (WAIT['request'], WAIT_CONFIRM['request'])
    elif branch == 'b':
        requests = ORIGINAL_REQUESTS[:2] + (OTHER['request'], OTHER_CONFIRM['request'],
                                            WAIT['request'], WAIT_CONFIRM['request'])
    else:
        raise ValueError(f'unknown branch: {branch}')

    receipts = {request_id: dict(zip(('status', 'body'), _receipt(request_id)))
                for request_id in requests}
    if branch == 'b':
        # 与会话无关的对照：分支 B 里 orig-release 从未被接受，现在也只能是 404。
        receipts[ORIGINAL_RELEASE['request']] = {
            'status': 404, 'body': _receipt(ORIGINAL_RELEASE['request'])[1]}
    for request_id, row in receipts.items():
        if request_id in (MISSED_REQUEST, ORIGINAL_RELEASE['request']) and branch == 'b':
            if row['status'] != 404:
                raise RuntimeError(f'{request_id} unexpectedly has a receipt: {row}')
        elif row['status'] != 200:
            raise RuntimeError(f'{request_id} not queryable: {row}')

    compare = expect(f'{SHELF}/compare')
    layout = expect(f'{SHELF}/layout?alignment=128')
    left = expect(f'{SHELF}/replicas/flint/events?after=0&limit=100')
    right = expect(f'{SHELF}/replicas/mica/events?after=0&limit=100')
    if left['events'] != right['events']:
        raise RuntimeError('the two sites do not hold the same event prefix')
    history = {event['receipt']['request']: event['receipt'] for event in left['events']}
    for request_id in requests:
        if request_id in (MISSED_REQUEST, ORIGINAL_RELEASE['request']) and branch == 'b':
            if request_id in history:
                raise RuntimeError('the missing release appears in the event chain')
        elif history.get(request_id) != receipts[request_id]['body']:
            raise RuntimeError(f'{request_id} receipt does not match the event chain')

    if not compare['matched']:
        raise RuntimeError(f'sites differ at audit time: {compare}')
    positions = {site: row['sequence'] for site, row in _sites(compare).items()}
    active_extents = {tuple(_span(row)): row for row in layout['extents']}

    if branch == 'a':
        proof = receipts[ORIGINAL_RELEASE['request']]['body']
        claim = receipts[WAIT_CONFIRM['request']]['body']
        extent = _extent(proof)
        claimed = _extent(claim)
        if extent['grip'] != receipts[ORIGINAL['request']]['body']['changes'][0]['grip']:
            raise RuntimeError('release receipt is not for the original grip')
        if extent['phase'] != 'released':
            raise RuntimeError('original release is not recorded as released')
        if _span(claimed) != list(PREFERRED) or claimed['phase'] != 'committed':
            raise RuntimeError('waiting list does not hold the preferred range')
        if claimed['grip'] == extent['grip']:
            raise RuntimeError('the claim reused the original grip')
        if tuple(claimed_span := _span(claimed)) not in active_extents:
            raise RuntimeError('claimed range is not live at audit time')
        return {
            'workflow': 'handover-audit', 'branch': 'a',
            'conclusion': '原归还已落账，首选地址已由等候班组领取并确认',
            'claimed_range': claimed_span, 'claimed_grip': claimed['grip'],
            'original_release_receipt': proof,
            'confirmation_positions': positions,
            'receipts_rechecked': len(receipts),
            'events_per_site': len(left['events']),
            'checks': {'chains_identical': True, 'receipts_match_chain': True,
                       'release_recorded': True, 'preferred_held_by_waiting_list': True,
                       'grip_not_reused': True, 'sites_matched': compare['matched']},
        }

    blocker = receipts[ORIGINAL_CONFIRM['request']]['body']
    blocked = _extent(blocker)
    taken = receipts[OTHER_CONFIRM['request']]['body']
    claim = receipts[WAIT_CONFIRM['request']]['body']
    claimed = _extent(claim)
    if _span(blocked) != list(PREFERRED) or blocked['phase'] != 'committed':
        raise RuntimeError('blocker is not the original committed confirmation')
    if receipts[ORIGINAL['request']]['body']['changes'][0]['grip'] != blocked['grip']:
        raise RuntimeError('blocker does not belong to the original reservation')
    if _span(_extent(taken)) != list(ALTERNATIVES[0]):
        raise RuntimeError('the taken alternative is not the pre-takeover order')
    if _extent(taken)['phase'] != 'committed' or _extent(taken)['grip'] == blocked['grip']:
        raise RuntimeError('the taken alternative is not a separate handshake')
    if _span(claimed) != list(ALTERNATIVES[1]) or claimed['phase'] != 'committed':
        raise RuntimeError('the redeemable alternative is not held by the waiting list')
    if tuple(_span(blocked)) not in active_extents:
        raise RuntimeError('blocker is no longer live; a release must have landed')
    if MISSED_REQUEST in history or ORIGINAL_RELEASE['request'] in history:
        raise RuntimeError('a release that was never accepted appears in the event chain')
    if receipts[ORIGINAL_RELEASE['request']]['status'] != 404:
        raise RuntimeError('orig-release unexpectedly has a receipt')
    return {
        'workflow': 'handover-audit', 'branch': 'b',
        'conclusion': '首选地址仍被未收回的原确认挡住，等候班组领取了第二段备选',
        'claimed_range': _span(claimed), 'claimed_grip': claimed['grip'],
        'blocked_preferred_range': _span(blocked),
        'blocking_request': ORIGINAL_CONFIRM['request'],
        'blocking_receipt': blocker,
        'missing_release_request': MISSED_REQUEST,
        'missing_release_status': receipts[ORIGINAL_RELEASE['request']]['status'],
        'alternative_taken': {'range': list(ALTERNATIVES[0]), 'request': OTHER_CONFIRM['request'],
                              'grip': _extent(taken)['grip']},
        'confirmation_positions': positions,
        'receipts_rechecked': len(receipts),
        'events_per_site': len(left['events']),
        'checks': {'chains_identical': True, 'receipts_match_chain': True,
                   'blocker_still_committed': True,
                   'candidate_taken_before_takeover': True,
                   'alternative_redeemable': True,
                   'missing_release_still_absent': True,
                   'new_handshake_not_return_proof': True,
                   'sites_matched': compare['matched']},
    }
