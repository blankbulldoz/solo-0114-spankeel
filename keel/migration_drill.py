"""End-to-end migration rehearsal for the r006 two-site range cutover.

This driver exercises the real HTTP entry point and the real two PostgreSQL
stations.  It is intentionally side-effecting against a drill environment:

* ``seed``      -- build the required real data volume with the *current*
                   (lo/hi) version: active hold, committed occupancies,
                   released grip ids and the old receipt chain, including the
                   canonical short hole ``[33,64)`` and two endpoint-touching
                   occupancies ``[128,160)`` + ``[160,192)``;
* ``baseline``  -- item-by-item allocation battery, HTTP boundary snapshots and
                   both-site persistent manifests *before* migration;
* ``battery``   -- replay the same battery after a migration phase and compare
                   every allocatable boundary / HTTP status / old receipt;
* ``load``      -- four shelf lanes + two deep lanes writing continuously while
                   shelf is switched old->new and back new->old; collects p99 and
                   per-receipt two-site verifiability;
* ``chain-snapshot`` / ``chain-diff`` -- prove migration reruns never rewrite
                   the journal receipt chain;
* ``verify``    -- aggregate all evidence into ``summary.json`` + ``REPORT.md``.

Environment: ``KEEL_URL`` (default http://gateway:8080),
``KEEL_CONTROL/FLINT/MICA`` DSNs and ``KEEL_EVIDENCE_DIR``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from math import ceil
from pathlib import Path
from threading import Event

import psycopg
from psycopg.rows import dict_row

from .client import request, token
from .config import SITES, dsn
from .evidence import chain, reconcile
from .identity import pack

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = Path(os.environ.get('KEEL_EVIDENCE_DIR', REPO_ROOT / 'evidence' / 'migration'))

SHELF_CAPACITY = 4096
DEEP_CAPACITY = 8192
P99_BUDGET_MS = 250
ALIGNMENTS = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024]
DEEP_ALIGNMENTS = [1, 16, 64]

OWNER = 'r006seed'
BATTERY_OWNER = 'r006bat'

# The deterministic allocation battery.  ``expect`` encodes the canonical
# geometry built by ``seed``; the comparison across phases is keyed by label and
# does not rely on these constants alone (baseline output is the oracle).
BATTERY = [
    {'label': 'hole-exact-31', 'length': 31, 'alignment': 1, 'expect': [33, 64]},
    {'label': 'hole-too-small-32', 'length': 32, 'alignment': 1, 'expect': [192, 224]},
    {'label': 'hole-align64-blocked', 'length': 1, 'alignment': 64, 'expect': [192, 193]},
    {'label': 'align32-big-gap', 'length': 32, 'alignment': 32, 'expect': [192, 224]},
    {'label': 'hole-align16-slice', 'length': 16, 'alignment': 16, 'expect': [48, 64]},
    {'label': 'align16-17-skips-hole', 'length': 17, 'alignment': 16, 'expect': [192, 209]},
    {'label': 'align64-64-big', 'length': 64, 'alignment': 64, 'expect': [192, 256]},
    {'label': 'big-gap-exact-3904', 'length': 3904, 'alignment': 1, 'expect': [192, 4096]},
    {'label': 'beyond-capacity-reject', 'length': 3905, 'alignment': 1, 'expect': None,
     'error': 'no_aligned_extent'},
    {'label': 'align1024-jump', 'length': 1024, 'alignment': 1024, 'expect': [1024, 2048]},
]


# --------------------------------------------------------------------------- #
# evidence helpers
# --------------------------------------------------------------------------- #

def now_ns() -> int:
    return time.time_ns()


def write_json(rel: str, payload) -> Path:
    path = EVIDENCE / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + '\n')
    return path


def read_json(rel: str):
    return json.loads((EVIDENCE / rel).read_text())


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def canonical_hash(value) -> str:
    return sha256_text(pack(value))


def expect_ok(path: str, payload=None, *, status: int = 200):
    actual, body = request(path, payload)
    if actual != status:
        raise RuntimeError(f'{path}: expected HTTP {status}, got {actual}: {body}')
    return body


def converge(pool: str = 'shelf', timeout: float = 20.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        _, report = request(f'/pools/{pool}/compare')
        last = report
        if report.get('matched'):
            return report
        time.sleep(0.025)
    raise RuntimeError(f'{pool} did not converge: {last}')


def db_connection(site: str):
    return psycopg.connect(dsn(site), row_factory=dict_row)


def chain_snapshot(site: str, label: str) -> dict:
    """Persistent snapshot of the receipt chain and boundary rows on one site."""
    with db_connection(site) as conn:
        tips = [dict(r) for r in conn.execute(
            'SELECT pool, sequence, digest, replays FROM tips ORDER BY pool').fetchall()]
        journal = [dict(r) for r in conn.execute(
            'SELECT pool, sequence, request, fingerprint, digest, body, origin, sent '
            'FROM journal ORDER BY pool, sequence').fetchall()]
        extents = [dict(r) for r in conn.execute(
            'SELECT pool, grip, owner, lo, hi, alignment, deadline, phase '
            'FROM extents ORDER BY pool, lo, hi, grip').fetchall()]
        span_rows = []
        has_span = conn.execute(
            "SELECT 1 FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid "
            "WHERE c.relname='extents' AND a.attname='span' AND NOT a.attisdropped").fetchone()
        if has_span:
            span_rows = [dict(r) for r in conn.execute(
                "SELECT pool, grip, span::text AS span FROM extents ORDER BY pool, grip").fetchall()]
    journal_index = [{
        'pool': j['pool'], 'sequence': j['sequence'], 'request': j['request'],
        'fingerprint': j['fingerprint'], 'digest': j['digest'], 'origin': j['origin'],
        'body_sha256': hashlib.sha256(pack(j['body']).encode()).hexdigest(),
    } for j in journal]
    chain_hash = canonical_hash([[j['pool'], j['sequence'], j['digest']] for j in journal_index])
    payload = {
        'site': site, 'label': label, 'taken_ns': now_ns(),
        'tips': tips, 'journal_count': len(journal_index),
        'journal': journal_index, 'chain_sha256': chain_hash,
        'journal_rows_sha256': canonical_hash(journal_index),
        'extents': extents, 'extents_sha256': canonical_hash(extents),
        'spans': span_rows, 'spans_sha256': canonical_hash(span_rows) if span_rows else None,
    }
    write_json(f'db/chain-{site}-{label}.json', payload)
    return payload


def diff_chain(site: str, a: str, b: str) -> dict:
    left, right = read_json(f'db/chain-{site}-{a}.json'), read_json(f'db/chain-{site}-{b}.json')
    checks = {
        'journal_chain_identical': left['journal_rows_sha256'] == right['journal_rows_sha256'],
        'chain_digest_identical': left['chain_sha256'] == right['chain_sha256'],
        'tips_identical': left['tips'] == right['tips'],
        'extent_boundaries_identical': left['extents_sha256'] == right['extents_sha256'],
        'native_spans_identical': left['spans_sha256'] == right['spans_sha256'],
        'journal_count': [left['journal_count'], right['journal_count']],
    }
    checks['migration_rerun_rewrote_receipt_chain'] = not (
        checks['journal_chain_identical'] and checks['chain_digest_identical'] and checks['tips_identical'])
    result = {'site': site, 'run_a': a, 'run_b': b, 'checks': checks,
              'idempotent_without_chain_rewrite': not checks['migration_rerun_rewrote_receipt_chain']}
    write_json(f'equivalence/chain-rerun-{site}.json', result)
    return result


# --------------------------------------------------------------------------- #
# seed volume (built through the real current-version HTTP API)
# --------------------------------------------------------------------------- #

def _fixed_reserve(pool, request, length, alignment, hold_seconds=120):
    return expect_ok(f'/pools/{pool}/reserve', {
        'request': request, 'owner': OWNER, 'length': length,
        'alignment': alignment, 'hold_seconds': hold_seconds})


def _fixed_change(pool, action, request, grip):
    return expect_ok(f'/pools/{pool}/grips/{action}',
                     {'request': request, 'owner': OWNER, 'grip': grip})


def seed() -> dict:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    operations = []

    def record(op, response, expected=None):
        ch = response['changes'][0] if response.get('changes') else None
        operations.append({'op': op, 'response': response, 'boundary':
                           [ch['lo'], ch['hi']] if ch else None, 'expected': expected})
        if expected is not None and ch is not None and [ch['lo'], ch['hi']] != expected:
            raise RuntimeError(f'seed geometry mismatch for {op}: '
                               f'got [{ch["lo"]},{ch["hi"]}) expected {expected}')

    # ---- shelf: the canonical short hole [33,64) + endpoint-touching pair ----
    r = _fixed_reserve('shelf', 'r006s-s1-left33', 33, 1)
    record('shelf.reserve s1 [0,33)', r, [0, 33])
    _fixed_change('shelf', 'confirm', 'r006s-s1-confirm', r['changes'][0]['grip'])

    r = _fixed_reserve('shelf', 'r006s-s2-wide64', 64, 64)
    record('shelf.reserve s2 [64,128)', r, [64, 128])
    _fixed_change('shelf', 'confirm', 'r006s-s2-confirm', r['changes'][0]['grip'])

    r = _fixed_reserve('shelf', 'r006s-s3-adja128', 32, 32)
    record('shelf.reserve s3 [128,160) HELD', r, [128, 160])  # 活动暂留

    r = _fixed_reserve('shelf', 'r006s-s4-adjb160', 32, 32)
    record('shelf.reserve s4 [160,192) committed', r, [160, 192])  # 端点相接第二块
    _fixed_change('shelf', 'confirm', 'r006s-s4-confirm', r['changes'][0]['grip'])

    r = _fixed_reserve('shelf', 'r006s-s5-ret17', 17, 16)
    record('shelf.reserve s5 [192,209)', r, [192, 209])
    _fixed_change('shelf', 'confirm', 'r006s-s5-confirm', r['changes'][0]['grip'])
    rel = _fixed_change('shelf', 'release', 'r006s-s5-release', r['changes'][0]['grip'])
    record('shelf.release s5 -> released id retained', rel)  # 已归还标识

    r = _fixed_reserve('shelf', 'r006s-s6-hole10', 10, 1)
    record('shelf.reserve s6 [33,43) inside hole', r, [33, 43])
    cx = _fixed_change('shelf', 'cancel', 'r006s-s6-cancel', r['changes'][0]['grip'])
    record('shelf.cancel s6 -> released (historical id in hole)', cx)

    # ---- deep: a smaller real volume on the second pool (active mica) -------
    r = _fixed_reserve('deep', 'r006s-d1-d0', 64, 64)
    record('deep.reserve d1 [0,64)', r, [0, 64])
    _fixed_change('deep', 'confirm', 'r006s-d1-confirm', r['changes'][0]['grip'])

    r = _fixed_reserve('deep', 'r006s-d2-d64', 16, 16)
    record('deep.reserve d2 [64,80) held', r, [64, 80])

    r = _fixed_reserve('deep', 'r006s-d3-d96', 16, 16)
    record('deep.reserve d3 [80,96)', r, [80, 96])
    _fixed_change('deep', 'confirm', 'r006s-d3-confirm', r['changes'][0]['grip'])
    _fixed_change('deep', 'release', 'r006s-d3-release', r['changes'][0]['grip'])

    converge('shelf')
    converge('deep')

    # Hard canonical assertions over the HTTP boundary views.
    layout64 = expect_ok('/pools/shelf/layout?alignment=64')
    hole64 = next(g for g in layout64['gaps'] if g['lo'] == 33 and g['hi'] == 64)
    assert hole64['aligned_room'] == 0, hole64
    layout1 = expect_ok('/pools/shelf/layout?alignment=1')
    assert any(g['lo'] == 33 and g['hi'] == 64 for g in layout1['gaps']), layout1['gaps']
    live_pairs = {(e['lo'], e['hi']) for e in layout1['extents']}
    assert (128, 160) in live_pairs and (160, 192) in live_pairs, live_pairs

    manifest = {
        'created_ns': now_ns(), 'owner': OWNER,
        'geometry': {
            'short_hole': [33, 64], 'short_hole_length': 31,
            'endpoint_adjacent_pair': [[128, 160], [160, 192]],
            'hole_aligned_room_at_64': hole64['aligned_room'],
        },
        'required_states': ['held: s3 [128,160)', 'committed: s1/s2/s4',
                           'released ids: s5 (released), s6 (cancelled->released)',
                           'old receipts: every deterministic request below'],
        'operations': operations,
    }
    write_json('seed-manifest.json', manifest)
    print(json.dumps({'seed': 'ok', 'operations': len(operations),
                      'geometry': manifest['geometry']}, ensure_ascii=False))
    return manifest


SEED_REQUEST_IDS = [
    'r006s-s1-left33', 'r006s-s1-confirm',
    'r006s-s2-wide64', 'r006s-s2-confirm',
    'r006s-s3-adja128',
    'r006s-s4-adjb160', 'r006s-s4-confirm',
    'r006s-s5-ret17', 'r006s-s5-confirm', 'r006s-s5-release',
    'r006s-s6-hole10', 'r006s-s6-cancel',
    'r006s-d1-d0', 'r006s-d1-confirm',
    'r006s-d2-d64',
    'r006s-d3-d96', 'r006s-d3-confirm', 'r006s-d3-release',
]
SEED_POOL = {rid: ('deep' if rid.startswith('r006s-d') else 'shelf') for rid in SEED_REQUEST_IDS}


# --------------------------------------------------------------------------- #
# layout + receipt snapshots and allocation battery
# --------------------------------------------------------------------------- #

def capture_layouts(phase: str) -> dict:
    saved = {}
    for pool, aligns in (('shelf', ALIGNMENTS), ('deep', DEEP_ALIGNMENTS)):
        for alignment in aligns:
            body = expect_ok(f'/pools/{pool}/layout?alignment={alignment}')
            rel = f'layouts/{phase}-{pool}-a{alignment}.json'
            write_json(rel, body)
            saved[f'{pool}-a{alignment}'] = rel
    return saved


def capture_seed_receipts(phase: str) -> list[str]:
    paths = []
    for rid in SEED_REQUEST_IDS:
        pool = SEED_POOL[rid]
        status, body = request(f'/pools/{pool}/receipts/{rid}')
        if status != 200:
            raise RuntimeError(f'old receipt {rid} not readable in phase {phase}: {status} {body}')
        rel = f'receipts/{phase}-{pool}-{rid}.json'
        write_json(rel, body)
        paths.append(rel)
    return paths


def run_battery(phase: str) -> dict:
    results = []
    for i, case in enumerate(BATTERY):
        tag = f'{phase}-{i:02d}-{case["label"]}'
        req = f'r006p-{tag}'[:64]
        started = now_ns()
        status, body = request('/pools/shelf/reserve', {
            'request': req, 'owner': BATTERY_OWNER, 'length': case['length'],
            'alignment': case['alignment'], 'hold_seconds': 30})
        ended = now_ns()
        row = {k: case[k] for k in ('label', 'length', 'alignment', 'expect')}
        row.update({'phase': phase, 'request': req, 'http_status': status,
                    'latency_ms': round((ended - started) / 1_000_000, 3)})
        if status != 200:
            row['error'] = body.get('error')
            if case.get('error'):
                row['expected_error'] = case['error']
        else:
            ch = body['changes'][0]
            row['boundary'] = [ch['lo'], ch['hi']]
            row['grip'] = ch['grip']
            row['sequence'] = body['sequence']
            row['epoch'] = body['epoch']
            cancel_req = f'r006c-{phase}-{i:02d}'
            cstatus, cbody = request('/pools/shelf/grips/cancel', {
                'request': cancel_req, 'owner': BATTERY_OWNER, 'grip': ch['grip']})
            row['cancel_http_status'] = cstatus
            if cstatus != 200:
                raise RuntimeError(f'battery cancel failed for {case["label"]}: {cstatus} {cbody}')
        results.append(row)
    write_json(f'battery-{phase}.json', {'phase': phase, 'results': results})
    return {'phase': phase, 'results': results}


def compare_battery(phase: str) -> dict:
    before = {r['label']: r for r in read_json('battery-before.json')['results']}
    current = {r['label']: r for r in read_json(f'battery-{phase}.json')['results']}
    rows = []
    identical = True
    for label, b in before.items():
        c = current[label]
        b_out = {'http_status': b['http_status'], 'error': b.get('error'),
                 'boundary': b.get('boundary')}
        c_out = {'http_status': c['http_status'], 'error': c.get('error'),
                 'boundary': c.get('boundary')}
        match = b_out == c_out
        identical &= match
        canonical = True
        if b.get('expect') is not None:
            canonical = b.get('boundary') == b['expect']
        elif b.get('error'):
            canonical = b.get('error') == b['error']
        rows.append({'label': label, 'before': b_out, 'after': c_out,
                     'boundary_identical': match, 'canonical_geometry_ok': canonical})
    report = {'phase': phase, 'item_by_item_identical': identical, 'rows': rows}
    write_json(f'equivalence/battery-{phase}.json', report)
    return report


GEOMETRY_KEYS = ('extents', 'gaps', 'free', 'largest_aligned', 'extent_digest')


def compare_layouts(phase: str) -> dict:
    rows = []
    identical = True
    for pool, aligns in (('shelf', ALIGNMENTS), ('deep', DEEP_ALIGNMENTS)):
        for alignment in aligns:
            b = read_json(f'layouts/baseline-{pool}-a{alignment}.json')
            c = read_json(f'layouts/{phase}-{pool}-a{alignment}.json')
            diffs = {k: (b.get(k), c.get(k)) for k in GEOMETRY_KEYS if b.get(k) != c.get(k)}
            # extents rows must match including grip/phase/deadline; compare canonical.
            match = not diffs
            identical &= match
            rows.append({'pool': pool, 'alignment': alignment, 'identical': match,
                         'diffs': {k: {'before': v[0], 'after': v[1]} for k, v in diffs.items()}})
    report = {'phase': phase, 'geometry_item_by_item_identical': identical, 'views': rows}
    write_json(f'equivalence/layout-{phase}.json', report)
    return report


def compare_receipts(phase: str) -> dict:
    rows = []
    identical = True
    for rid in SEED_REQUEST_IDS:
        pool = SEED_POOL[rid]
        b = read_json(f'receipts/baseline-{pool}-{rid}.json')
        c = read_json(f'receipts/{phase}-{pool}-{rid}.json')
        match = b == c
        identical &= match
        rows.append({'request': rid, 'pool': pool, 'identical': match,
                     'sequence': c.get('sequence'), 'site': c.get('site'),
                     'epoch': c.get('epoch')})
    report = {'phase': phase, 'old_receipts_item_by_item_identical': identical, 'receipts': rows}
    write_json(f'equivalence/receipts-{phase}.json', report)
    return report


def baseline() -> dict:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    battery = run_battery('before')
    capture_layouts('baseline')
    capture_seed_receipts('baseline')
    converge('shelf')
    converge('deep')
    for site in SITES:
        chain_snapshot(site, 'baseline')
    # Direct raw table dumps as the persistent "real data volume" evidence.
    for site in SITES:
        with db_connection(site) as conn:
            tables = {}
            for table in ('tips', 'extents', 'journal'):
                tables[table] = [dict(r) for r in conn.execute(
                    f'SELECT * FROM {table} ORDER BY 1,2' if table != 'tips'
                    else 'SELECT * FROM tips ORDER BY pool').fetchall()]
            write_json(f'db/raw-{site}-baseline.json', tables)
    summary = {
        'baseline_ns': now_ns(),
        'battery_cases': len(battery['results']),
        'canonical_hole': [33, 64],
        'canonical_adjacent_pair': [[128, 160], [160, 192]],
        'evidence_dir': str(EVIDENCE),
    }
    write_json('baseline-summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False))
    return summary


def battery_phase(phase: str) -> dict:
    run_battery(phase)
    capture_layouts(phase)
    capture_seed_receipts(phase)
    b = compare_battery(phase)
    l = compare_layouts(phase)
    r = compare_receipts(phase)
    ok = b['item_by_item_identical'] and l['geometry_item_by_item_identical'] \
        and r['old_receipts_item_by_item_identical']
    result = {'phase': phase, 'all_identical': ok,
              'battery': b['item_by_item_identical'],
              'layouts': l['geometry_item_by_item_identical'],
              'receipts': r['old_receipts_item_by_item_identical']}
    write_json(f'equivalence/{phase}-overall.json', result)
    print(json.dumps(result, ensure_ascii=False))
    if not ok:
        raise SystemExit(f'equivalence mismatch in phase {phase}')
    return result


# --------------------------------------------------------------------------- #
# continuous load + two switchovers
# --------------------------------------------------------------------------- #

def _percentile(sorted_values, q):
    if not sorted_values:
        return 0.0
    return round(sorted_values[ceil(q * len(sorted_values)) - 1], 2)


def lane(pool, worker, stop, samples, interval):
    base = f'/pools/{pool}'
    owner = f'r006-load-{pool}-{worker}'
    # Stagger starts so switch requests land inside active request windows.
    stop.wait(worker * 0.017 + (0.05 if pool == 'deep' else 0.0))

    def send(kind, route, fields, request_id):
        args = {**fields, 'owner': owner, 'request': request_id}
        t0 = now_ns()
        status, result = request(f'{base}/{route}', args)
        t1 = now_ns()
        samples.append({'kind': kind, 'pool': pool, 'worker': worker,
                        'request': request_id, 'http_status': status,
                        'ok': status == 200 and not result.get('repeated'),
                        'latency_ms': round((t1 - t0) / 1_000_000, 3),
                        'start_ns': t0, 'end_ns': t1,
                        'epoch': result.get('epoch'), 'sequence': result.get('sequence'),
                        'error': result.get('error') if status != 200 else None,
                        'response': result})
        return status, result

    while not stop.is_set():
        rid = token('hold')
        status, held = send('reserve', 'reserve',
                            {'length': 11 + worker, 'alignment': 16, 'hold_seconds': 30}, rid)
        if status != 200:
            break
        grip = held['changes'][0]['grip']
        send('confirm', 'grips/confirm', {'grip': grip}, token('commit'))
        send('release', 'grips/release', {'grip': grip}, token('drop'))
        stop.wait(interval)


def switch_pool(epoch: int, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    t0 = now_ns()
    while time.monotonic() < deadline:
        status, body = request('/pools/shelf/switch', {'epoch': epoch})
        t1 = now_ns()
        if status == 200:
            return {'ok': True, 'status': status, 'response': body,
                    'client_start_ns': t0, 'client_end_ns': t1, 'attempts': 1}
        last = {'status': status, 'body': body}
        if body.get('error') == 'epoch_changed':
            raise RuntimeError(f'switch epoch conflict: {body}')
        time.sleep(0.02)
    raise RuntimeError(f'switch did not succeed: {last}')


def _server_marker_ns(switch_response: dict) -> int | None:
    occurred = switch_response.get('occurred')
    if not occurred:
        return None
    return int(datetime.fromisoformat(occurred).timestamp() * 1_000_000_000)


def _window_stats(samples, marker_ns):
    if marker_ns is None:
        return None
    return {
        'finished_before_marker': sum(s['end_ns'] < marker_ns for s in samples),
        'started_after_marker': sum(s['start_ns'] > marker_ns for s in samples),
        'in_flight_at_marker': sum(s['start_ns'] <= marker_ns <= s['end_ns'] for s in samples),
        'overlaps_switch_http_window': sum(
            s['start_ns'] <= _SWITCH_WIN['end'] and _SWITCH_WIN['start'] <= s['end_ns']
            for s in samples),
    }


_SWITCH_WIN = {'start': 0, 'end': 0}


SHELF_LANE_INTERVAL = 0.22
DEEP_LANE_INTERVAL = 0.06
LANE_PLAN = [
    ('shelf', 0, SHELF_LANE_INTERVAL), ('shelf', 1, SHELF_LANE_INTERVAL),
    ('shelf', 2, SHELF_LANE_INTERVAL), ('shelf', 3, SHELF_LANE_INTERVAL),
    ('deep', 4, DEEP_LANE_INTERVAL), ('deep', 5, DEEP_LANE_INTERVAL),
]


def run_wave(name: str, sustain: float, *, do_switch: bool) -> dict:
    report0 = expect_ok('/pools/shelf/compare')
    epoch = report0['epoch']
    active_before = report0['active']
    stop = Event()
    samples: list[dict] = []
    jobs = []
    lane_errors: list[str] = []
    executor = ThreadPoolExecutor(max_workers=6)
    try:
        for target, index, interval in LANE_PLAN:
            jobs.append(executor.submit(lane, target, index, stop, samples, interval))
        time.sleep(2.0)  # let all six lanes ramp and mirror flow
        # Ensure traffic has advanced the shelf chain before switching.
        deadline = time.monotonic() + 15
        seq = report0['replicas'][active_before]['sequence']
        advanced = False
        while time.monotonic() < deadline:
            _, cmp = request('/pools/shelf/compare')
            if cmp['replicas'][active_before]['sequence'] >= seq + 12 and cmp['matched']:
                advanced = True
                break
            time.sleep(0.025)
        if not advanced:
            raise RuntimeError(f'{name}: shelf chain did not advance/converge before switch')
        converge('shelf')  # keep replication lag near zero so the cut is fast
        switch_info = None
        if do_switch:
            _, current = request('/pools/shelf/compare')
            sw = switch_pool(current['epoch'], timeout=30)
            _SWITCH_WIN.update(start=sw['client_start_ns'], end=sw['client_end_ns'])
            switch_info = {**sw['response'], 'client_start_ns': sw['client_start_ns'],
                           'client_end_ns': sw['client_end_ns'],
                           'server_marker_ns': _server_marker_ns(sw['response']),
                           'client_http_ms': round((sw['client_end_ns'] - sw['client_start_ns']) / 1e6, 2)}
            # Keep writing across the switch and into the new routing era.
            time.sleep(sustain)
        else:
            time.sleep(sustain)
    finally:
        # Never leave client lanes running after the orchestrator moves on.
        stop.set()
        for job in jobs:
            try:
                job.result(timeout=45)
            except Exception as exc:  # noqa: BLE001
                lane_errors.append(repr(exc))
        executor.shutdown(wait=True)
    converge('shelf', timeout=60)
    converge('deep', timeout=60)
    if lane_errors:
        raise RuntimeError(f'{name}: lane errors: {lane_errors[:3]}')

    lat = sorted(s['latency_ms'] for s in samples)
    write_json(f'samples-{name}.json', samples)
    by_pool = {}
    for p in ('shelf', 'deep'):
        pl = sorted(s['latency_ms'] for s in samples if s['pool'] == p)
        by_pool[p] = {'writes': len(pl), 'p50_ms': _percentile(pl, 0.50),
                      'p95_ms': _percentile(pl, 0.95), 'p99_ms': _percentile(pl, 0.99),
                      'max_ms': round(max(pl), 2) if pl else 0.0}
    failures = [s for s in samples if not s['ok']]
    marker = switch_info['server_marker_ns'] if switch_info else None
    windows = {p: _window_stats([s for s in samples if s['pool'] == p], marker)
               for p in ('shelf', 'deep')} if switch_info else None
    epoch_dist = {}
    for s in samples:
        if s.get('epoch') is not None:
            epoch_dist[str(s['epoch'])] = epoch_dist.get(str(s['epoch']), 0) + 1
    shelf_epochs = sorted({s['epoch'] for s in samples
                           if s['pool'] == 'shelf' and s.get('epoch') is not None})
    report = {
        'wave': name, 'active_before': active_before,
        'epoch_before': epoch, 'switch': switch_info,
        'samples_total': len(samples), 'failures': len(failures),
        'failure_details': failures[:10],
        'latency_ms': {'p50': _percentile(lat, 0.50), 'p95': _percentile(lat, 0.95),
                       'p99': _percentile(lat, 0.99), 'max': round(max(lat), 2) if lat else 0.0},
        'by_pool': by_pool, 'epoch_distribution': epoch_dist,
        'shelf_epochs': shelf_epochs, 'switch_windows': windows,
    }
    write_json(f'wave-{name}.json', report)
    if failures:
        raise RuntimeError(f'{name}: {len(failures)} failed writes: {failures[:3]}')
    return report


def _chain_map(pool: str, site: str) -> dict:
    """Full ordered event chain from one site API, keyed by request id."""
    events = chain(f'/pools/{pool}', site)
    return {e['receipt']['request']: e['receipt'] for e in events}


def load_session(sustain: float) -> dict:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    w1 = run_wave('wave1', sustain, do_switch=True)
    # Quiet deterministic equivalence window while shelf is served by the
    # newly migrated site (mica in the documented topology).
    after_new = battery_phase('after-new')
    w2 = run_wave('wave2', sustain, do_switch=True)
    after_rollback = battery_phase('after-rollback')

    # The documented topology: shelf starts on flint (still lo/hi when mica is
    # upgraded first); wave1 moves it to the native-range site mica, wave2 moves
    # it back to the still-working legacy site flint.
    assert w1['switch'] and w1['switch']['active'] == 'mica', w1['switch']
    assert w1['switch']['active'] != w1['active_before']
    assert w2['switch'] and w2['switch']['active'] == 'flint', w2['switch']
    assert w2['switch']['active'] == w1['active_before'] == 'flint'
    assert w1['switch']['epoch'] == w1['epoch_before'] + 1
    assert w2['switch']['epoch'] == w2['epoch_before'] + 1
    # The six clients keep writing on both sides of every switch marker, and the
    # four shelf lanes are served by both routing generations inside each wave.
    for wave in (w1, w2):
        for pool in ('shelf', 'deep'):
            win = wave['switch_windows'][pool]
            assert win is not None, (wave['wave'], pool)
            assert win['finished_before_marker'] > 0, (wave['wave'], pool, win)
            assert win['started_after_marker'] > 0, (wave['wave'], pool, win)
        shelf_epochs = set(wave['shelf_epochs'])
        assert wave['epoch_before'] in shelf_epochs, wave['wave']
        assert wave['switch']['epoch'] in shelf_epochs, wave['wave']

    samples = []
    for name in ('wave1', 'wave2'):
        samples.extend(read_json(f'samples-{name}.json'))
    lat = sorted(s['latency_ms'] for s in samples)
    p99 = _percentile(lat, 0.99)
    headline = {
        'session_ns': now_ns(), 'clients': {'shelf_lanes': 4, 'deep_lanes': 2},
        'writes_total': len(samples),
        'successful_writes': sum(s['ok'] for s in samples),
        'unexpected_failures': sum(not s['ok'] for s in samples),
        'p50_ms': _percentile(lat, 0.50), 'p95_ms': _percentile(lat, 0.95),
        'p99_ms': p99, 'budget_ms': P99_BUDGET_MS, 'p99_within_budget': p99 <= P99_BUDGET_MS,
        'wave1': {'switch': w1['switch'], 'latency_p99_ms': w1['latency_ms']['p99'],
                  'samples_total': w1['samples_total'], 'failures': w1['failures'],
                  'shelf_epochs': w1['shelf_epochs'], 'switch_windows': w1['switch_windows']},
        'wave2': {'switch': w2['switch'], 'latency_p99_ms': w2['latency_ms']['p99'],
                  'samples_total': w2['samples_total'], 'failures': w2['failures'],
                  'shelf_epochs': w2['shelf_epochs'], 'switch_windows': w2['switch_windows']},
        'equivalence': {'after_new': after_new, 'after_rollback': after_rollback},
    }

    # Every successful load receipt must be复核 on BOTH stations via their
    # ordered persistent event streams, and the two chains must be identical.
    crosscheck = {'pools': {}}
    for pool, capacity in (('shelf', SHELF_CAPACITY), ('deep', DEEP_CAPACITY)):
        flint_map = _chain_map(pool, 'flint')
        mica_map = _chain_map(pool, 'mica')
        pool_samples = [s for s in samples if s['pool'] == pool and s['ok']]
        missing = []
        mismatched = []
        for s in pool_samples:
            req = s['request']
            wanted = {k: v for k, v in s['response'].items() if k != 'repeated'}
            if flint_map.get(req) != wanted:
                missing.append({'request': req, 'site': 'flint'})
            if mica_map.get(req) != wanted:
                missing.append({'request': req, 'site': 'mica'})
        # Full-chain recomputation / digest verification and live-state recompute.
        accepted = [s['response'] for s in pool_samples]
        reconcile_report = reconcile(f'/pools/{pool}', capacity, accepted)
        crosscheck['pools'][pool] = {
            'load_receipts': len(pool_samples),
            'chain_events_flint': len(flint_map), 'chain_events_mica': len(mica_map),
            'missing_or_mismatched': missing,
            'both_sites_verifiable': not missing,
            'reconcile': reconcile_report,
        }
    headline['receipt_crosscheck'] = crosscheck
    write_json('load-report.json', headline)
    print(json.dumps({'p99_ms': p99, 'within': p99 <= P99_BUDGET_MS,
                      'writes': len(samples), 'crosscheck':
                      {p: v['both_sites_verifiable'] for p, v in crosscheck['pools'].items()}},
                     ensure_ascii=False, indent=2))
    if headline['unexpected_failures'] or not headline['p99_within_budget']:
        raise SystemExit('load session failed its gates')
    if any(not v['both_sites_verifiable'] for v in crosscheck['pools'].values()):
        raise SystemExit('receipts not verifiable on both sites')
    return headline


# --------------------------------------------------------------------------- #
# final aggregation + human report
# --------------------------------------------------------------------------- #

def finalize_load() -> dict:
    """Rebuild ``load-report.json`` + two-site receipt crosscheck from the
    wave/sample artifacts already collected by ``load`` (also useful after an
    interrupted aggregation step)."""
    w1 = read_json('wave-wave1.json')
    w2 = read_json('wave-wave2.json')
    after_new = read_json('equivalence/after-new-overall.json')
    after_rollback = read_json('equivalence/after-rollback-overall.json')
    samples = []
    for name in ('wave1', 'wave2'):
        samples.extend(read_json(f'samples-{name}.json'))
    lat = sorted(s['latency_ms'] for s in samples)
    p99 = _percentile(lat, 0.99)
    headline = {
        'session_ns': now_ns(), 'clients': {'shelf_lanes': 4, 'deep_lanes': 2},
        'writes_total': len(samples),
        'successful_writes': sum(s['ok'] for s in samples),
        'unexpected_failures': sum(not s['ok'] for s in samples),
        'p50_ms': _percentile(lat, 0.50), 'p95_ms': _percentile(lat, 0.95),
        'p99_ms': p99, 'budget_ms': P99_BUDGET_MS, 'p99_within_budget': p99 <= P99_BUDGET_MS,
        'wave1': {'switch': w1['switch'], 'latency_p99_ms': w1['latency_ms']['p99'],
                  'samples_total': w1['samples_total'], 'failures': w1['failures'],
                  'shelf_epochs': w1.get('shelf_epochs'), 'switch_windows': w1['switch_windows']},
        'wave2': {'switch': w2['switch'], 'latency_p99_ms': w2['latency_ms']['p99'],
                  'samples_total': w2['samples_total'], 'failures': w2['failures'],
                  'shelf_epochs': w2.get('shelf_epochs'), 'switch_windows': w2['switch_windows']},
        'equivalence': {'after_new': after_new, 'after_rollback': after_rollback},
    }
    crosscheck = {'pools': {}}
    for pool, capacity in (('shelf', SHELF_CAPACITY), ('deep', DEEP_CAPACITY)):
        flint_map = _chain_map(pool, 'flint')
        mica_map = _chain_map(pool, 'mica')
        pool_samples = [s for s in samples if s['pool'] == pool and s['ok']]
        missing = []
        for s in pool_samples:
            wanted = {k: v for k, v in s['response'].items() if k != 'repeated'}
            if flint_map.get(s['request']) != wanted:
                missing.append({'request': s['request'], 'site': 'flint'})
            if mica_map.get(s['request']) != wanted:
                missing.append({'request': s['request'], 'site': 'mica'})
        accepted = [s['response'] for s in pool_samples]
        reconcile_report = reconcile(f'/pools/{pool}', capacity, accepted)
        crosscheck['pools'][pool] = {
            'load_receipts': len(pool_samples),
            'chain_events_flint': len(flint_map), 'chain_events_mica': len(mica_map),
            'missing_or_mismatched': missing,
            'both_sites_verifiable': not missing,
            'reconcile': reconcile_report,
        }
    headline['receipt_crosscheck'] = crosscheck
    write_json('load-report.json', headline)
    print(json.dumps({'p99_ms': p99, 'within': p99 <= P99_BUDGET_MS,
                      'writes': len(samples), 'crosscheck':
                      {p: v['both_sites_verifiable'] for p, v in crosscheck['pools'].items()}},
                     ensure_ascii=False, indent=2))
    if headline['unexpected_failures'] or not headline['p99_within_budget']:
        raise SystemExit('load session failed its gates')
    if any(not v['both_sites_verifiable'] for v in crosscheck['pools'].values()):
        raise SystemExit('receipts not verifiable on both sites')
    return headline


def verify() -> dict:
    required = [
        'seed-manifest.json', 'baseline-summary.json', 'battery-before.json',
        'battery-after-new.json', 'battery-after-rollback.json',
        'load-report.json', 'equivalence/battery-after-new.json',
        'equivalence/battery-after-rollback.json',
        'equivalence/layout-after-new.json', 'equivalence/layout-after-rollback.json',
        'equivalence/receipts-after-new.json', 'equivalence/receipts-after-rollback.json',
        'equivalence/chain-rerun-flint.json', 'equivalence/chain-rerun-mica.json',
        'migration-flint-report.json', 'migration-mica-report.json',
        'battery-final.json', 'equivalence/final-overall.json',
        'range-semantics.json',
    ]
    presence = {rel: (EVIDENCE / rel).exists() for rel in required}
    load = read_json('load-report.json') if (EVIDENCE / 'load-report.json').exists() else {}
    idem = {}
    for site in SITES:
        p = EVIDENCE / f'equivalence/chain-rerun-{site}.json'
        if p.exists():
            idem[site] = read_json(f'equivalence/chain-rerun-{site}.json')
    mig = {}
    for site in SITES:
        p = EVIDENCE / f'migration-{site}-report.json'
        if p.exists():
            mig[site] = read_json(f'migration-{site}-report.json')

    battery_ok = all(
        read_json(f'equivalence/{kind}-{phase}.json').get(
            'item_by_item_identical' if kind == 'battery' else
            'geometry_item_by_item_identical' if kind == 'layout' else
            'old_receipts_item_by_item_identical')
        for phase in ('after-new', 'after-rollback')
        for kind in ('battery', 'layout', 'receipts')
        if (EVIDENCE / f'equivalence/{kind}-{phase}.json').exists())
    final_overall = EVIDENCE / 'equivalence/final-overall.json'
    final_ok = True
    if final_overall.exists():
        final_ok = read_json('equivalence/final-overall.json').get('all_identical', False)
    range_sem = read_json('range-semantics.json') if (EVIDENCE / 'range-semantics.json').exists() else {}
    range_sem_ok = bool(range_sem.get('all_sites_pass'))
    gates = {
        'all_evidence_present': all(presence.values()),
        'p99_within_250ms': load.get('p99_within_budget', False),
        'zero_unexpected_write_failures': load.get('unexpected_failures', 1) == 0,
        'receipts_verifiable_both_sites': all(
            v.get('both_sites_verifiable')
            for v in load.get('receipt_crosscheck', {}).get('pools', {}).values()),
        'equivalence_identical': battery_ok,
        'final_fully_migrated_phase_identical': final_ok,
        'range_native_semantics_proven': range_sem_ok,
        'migration_idempotent_chain_untouched': all(
            v.get('idempotent_without_chain_rewrite') for v in idem.values()) and len(idem) == 2,
        'both_sites_native_range': all(
            mig.get(site, {}).get('verification', {}).get('span_type') == 'int4range'
            and mig.get(site, {}).get('verification', {}).get('parity_rows')
            == mig.get(site, {}).get('verification', {}).get('total_rows')
            and not mig.get(site, {}).get('verification', {}).get('overlapping_live_pairs')
            for site in SITES),
    }
    summary = {'verified_ns': now_ns(), 'evidence_dir': str(EVIDENCE), 'gates': gates,
               'overall_pass': all(gates.values()),
               'p99_ms': load.get('p99_ms'), 'writes_total': load.get('writes_total'),
               'migration': {s: {'span_type': m.get('verification', {}).get('span_type'),
                                 'total_rows': m.get('verification', {}).get('total_rows'),
                                 'ranged_rows': m.get('verification', {}).get('ranged_rows'),
                                 'runs': len(m.get('verification', {}).get('migration_runs', []))}
                             for s, m in mig.items()},
               'idempotency': idem, 'presence': presence}
    write_json('summary.json', summary)
    _write_report(summary, load, mig, idem)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not summary['overall_pass']:
        raise SystemExit('verification gates failed')
    return summary


def _fmt_ms(v):
    return f'{v} ms' if isinstance(v, (int, float)) else 'n/a'


def _write_report(summary, load, mig, idem) -> None:
    lines = []
    lines.append('# 尺隙 Spankeel · 两站区段边界原生整数区间迁移演练证据报告')
    lines.append('')
    lines.append(f'- 生成时间(ns)：`{summary["verified_ns"]}`')
    lines.append(f'- 证据目录：`{summary["evidence_dir"]}`')
    lines.append('- 拓扑：三台独立 PostgreSQL 17（control / flint / mica）+ Redis 7.4 Streams；'
                 'HTTP 入口贯穿种子、迁移、两次换站与复核。')
    lines.append('')
    lines.append('## 1. 演练数据卷（当前 lo/hi 版本经真实 HTTP 建出）')
    lines.append('')
    lines.append('- 短孔：shelf 上 `[0,33)`（已确认）与 `[64,128)`（已确认，对齐 64）之间留出 '
                 '`[33,64)`，长度 31；对齐 64 时 aligned_room=0。')
    lines.append('- 端点相接两块：`[128,160)`（活动暂留 held）与 `[160,192)`（已确认 committed），'
                 '共享端点 160，半开区间下原生 `&&` 判定不相交。')
    lines.append('- 已归还标识：`[192,209)` 确认后 release（grip 留账）；`[33,43)` 暂留取消后 '
                 '以 released 身份留在短孔内。')
    lines.append('- deep 池另有 `[0,64)` 已确认、`[64,80)` 活动暂留、`[80,96)` 已归还。')
    lines.append('- 全部确定性请求号与回执见 `seed-manifest.json`，旧回执原文见 '
                 '`receipts/baseline-*.json`，两站原始表导出见 `db/raw-*-baseline.json`。')
    lines.append('')
    lines.append('## 2. 滚动升级顺序（只先换一站）')
    lines.append('')
    lines.append('1. 旧版代码网关+镜像构建并复核数据卷，固化升级前基线（`battery-before.json`、'
                 '`layouts/baseline-*`、`db/chain-*-baseline.json`）。')
    lines.append('2. 仅对 **mica** 执行 `python -m keel.migrate --site mica`：新增 `span int4range`、'
                 '回填全部历史行、同步触发器、NOT NULL/一致性 CHECK、活动区段部分 GiST 排他约束。'
                 '此时 shelf 写权仍在旧站 flint（lo/hi 旧schema）；deep 写权在已升级的 mica，'
                 '两路 deep 客户端事件持续镜像到仍是旧 schema 的 flint，旧站照常接收镜像。')
    lines.append('3. 新代码网关/镜像启动（按站识别 span 方言，HTTP 契约仍是 lo/hi），mica 追平后，'
                 '在 4+2 客户端持续写入下把 shelf 从 flint 切到 mica（第一次换站，旧→新）。')
    lines.append('4. 静默窗口重放同一电池并逐项比对（`equivalence/battery-after-new.json`、'
                 '`layout-after-new.json`、`receipts-after-new.json`）。')
    lines.append('5. 第二轮持续写入中把 shelf 从 mica 切回仍可工作的 flint（第二次换站，新→旧），'
                 '随后停止流量并双站复核。')
    lines.append('6. 最后迁移 flint，并对两站各重复运行一次迁移，验证幂等与回执链不被重写。')
    lines.append('')
    lines.append('## 3. 逐项一致性结论')
    lines.append('')
    lines.append('| 阶段 | 分配电池边界/HTTP | 布局几何快照 | 旧回执原文 |')
    lines.append('| --- | --- | --- | --- |')
    for phase, zh in (('after-new', '切到新站 mica 后'), ('after-rollback', '切回旧站 flint 后')):
        b = read_json(f'equivalence/battery-{phase}.json')['item_by_item_identical']
        l = read_json(f'equivalence/layout-{phase}.json')['geometry_item_by_item_identical']
        r = read_json(f'equivalence/receipts-{phase}.json')['old_receipts_item_by_item_identical']
        lines.append(f'| {zh} `{phase}` | {"✅ 逐项一致" if b else "❌"} | '
                     f'{"✅ 逐项一致" if l else "❌"} | {"✅ 逐项一致" if r else "❌"} |')
    lines.append('')
    lines.append('关键电池用例（升级前→升级后边界完全相同）：')
    lines.append('')
    lines.append('| 用例 | 参数 | 升级前结果 | 升级后结果 |')
    lines.append('| --- | --- | --- | --- |')
    before = {r['label']: r for r in read_json('battery-before.json')['results']}
    for phase in ('after-new', 'after-rollback'):
        cur = {r['label']: r for r in read_json(f'battery-{phase}.json')['results']}
        lines.append(f'| {phase} | | | |')
        for label, b in before.items():
            c = cur[label]
            bv = b.get('boundary') or f"HTTP {b['http_status']} {b.get('error') or ''}"
            cv = c.get('boundary') or f"HTTP {c['http_status']} {c.get('error') or ''}"
            lines.append(f"| {label} | len={b['length']},a={b['alignment']} | `{bv}` | `{cv}` |")
    lines.append('')
    lines.append('## 4. 持久证据：历史数据确已迁成原生区间')
    lines.append('')
    for site in SITES:
        v = mig.get(site, {}).get('verification', {})
        lines.append(
            f"- **{site}**：`span` 类型 `{v.get('span_type')}`；"
            f"总行 {v.get('total_rows')}，已区间化 {v.get('ranged_rows')}，"
            f"与 lo/hi 半开边界一致 {v.get('parity_rows')}；"
            f"活动区间相交对 {len(v.get('overlapping_live_pairs', []))}；"
            f"迁移台账 runs={len(v.get('migration_runs', []))}。")
        for c in v.get('constraints', []):
            if c['name'] in (PARITY, OVERLAP):
                lines.append(f"  - 约束 `{c['name']}`：`{c['definition']}`")
    rs_path = EVIDENCE / 'range-semantics.json'
    if rs_path.exists():
        rs = json.loads(rs_path.read_text())
        lines.append('')
        lines.append('原生区间算子与排他约束探针（详见 `range-semantics.json`）：')
        for site in rs.get('sites', []):
            lines.append(f"- **{site['site']}**：`span={site.get('span_type')}`，"
                         f"当前 {site['parity']['total']} 行全部区间化且边界一致；"
                         f"短孔 `[33,64)` 与两堵墙 `&&` 不相交、`-|-` 端点相接="
                         f"{all(r['adjacent_to_hole'] for r in site.get('hole_touches_walls', []))}；"
                         f"相接对 `[128,160)`/`[160,192)` overlap={site['adjacent_pair'].get('overlap')}、"
                         f"adjacent={site['adjacent_pair'].get('adjacent')}；"
                         f"重叠活插入被 `{site['overlap_probe'].get('constraint')}` 拒绝="
                         f"{site['overlap_probe'].get('rejected')}；相邻插入被接受并回滚="
                         f"{site['adjacent_probe'].get('accepted')}；断言全过={site['all_pass']}。")
    lines.append('')
    lines.append('## 5. 幂等：重复迁移不重写回执链')
    lines.append('')
    for site in SITES:
        d = idem.get(site, {})
        chk = d.get('checks', {})
        lines.append(
            f"- **{site}** 两次迁移后：回执链逐行哈希一致={chk.get('journal_chain_identical')}，"
            f"链摘要一致={chk.get('chain_digest_identical')}，tips 一致={chk.get('tips_identical')}，"
            f"边界行一致={chk.get('extent_boundaries_identical')}，"
            f"span 一致={chk.get('native_spans_identical')}；"
            f"结论 `idempotent_without_chain_rewrite={d.get('idempotent_without_chain_rewrite')}`。")
    lines.append('')
    lines.append('## 6. 两次换站期间的持续写入与 p99')
    lines.append('')
    lines.append(f"- 客户端：4 路 shelf 层架 + 2 路 deep 深槽，每轮 reserve→confirm→release 三个有效写。")
    lines.append(f"- 有效写总数：{load.get('writes_total')}，成功：{load.get('successful_writes')}，"
                 f"意外失败：{load.get('unexpected_failures')}。")
    lines.append(f"- 延迟：p50={load.get('p50_ms')} ms，p95={load.get('p95_ms')} ms，"
                 f"**p99={load.get('p99_ms')} ms**，预算 {P99_BUDGET_MS} ms，"
                 f"达标={load.get('p99_within_budget')}。")
    for wave_key, title in (('wave1', '第一次换站 flint→mica（旧→新）'),
                            ('wave2', '第二次换站 mica→flint（新→旧）')):
        w = load.get(wave_key, {})
        sw = w.get('switch', {})
        wins = w.get('switch_windows') or {}
        sh, dp = wins.get('shelf', {}), wins.get('deep', {})
        lines.append(
            f"- {title}：切换 HTTP 耗时 {sw.get('client_http_ms')} ms，"
            f"响应 active={sw.get('active')} epoch={sw.get('epoch')}；"
            f"本波有效写样本 {w.get('samples_total')}，失败 {w.get('failures')}，"
            f"shelf 回执跨越代次 {w.get('shelf_epochs')}，该波 p99={w.get('latency_p99_ms')} ms。")
        lines.append(
            f"  - 换站标记前完成 / 标记后开始的写：shelf "
            f"{sh.get('finished_before_marker')} / {sh.get('started_after_marker')}，"
            f"deep {dp.get('finished_before_marker')} / {dp.get('started_after_marker')}；"
            f"标记时刻在途 shelf={sh.get('in_flight_at_marker')}、deep={dp.get('in_flight_at_marker')}；"
            f"与切换 HTTP 窗口几何重叠 shelf={sh.get('overlaps_switch_http_window')}、"
            f"deep={dp.get('overlaps_switch_http_window')}（切换在追平后仅数毫秒，连续性以标记两侧计数与代次跨越为准）。")
    cc = load.get('receipt_crosscheck', {}).get('pools', {})
    for pool, info in cc.items():
        lines.append(f"- 池 `{pool}`：负载成功回执 {info.get('load_receipts')} 条，"
                     f"flint 链事件 {info.get('chain_events_flint')}、mica 链事件 "
                     f"{info.get('chain_events_mica')}，两边均可复核="
                     f"{info.get('both_sites_verifiable')}，链重算事件数="
                     f"{info.get('reconcile', {}).get('events')}。")
    lines.append('')
    lines.append('## 7. 项目自带演练回归（同一套 keel.rehearsal，两种 schema 方言）')
    lines.append('')
    lines.append('隔离环境 `keel_rh`（独立库 + Redis DB1 + 端口 18115）上，用仓库自带的 '
                 '`python -m keel.rehearsal {lifecycle,placement,traffic}` 各跑两遍：'
                 '升级前 lo/hi 旧 schema 与迁移后 int4range schema，输出存于 `rehearsal/`。')
    lines.append('')
    lines.append('| 套件 | schema | 关键结果 | p99 | 结论 |')
    lines.append('| --- | --- | --- | --- | --- |')
    rehe = EVIDENCE / 'rehearsal'
    rehe_rows = [
        ('lifecycle.json', 'lo/hi（v0）', 'blocked_hole=[33,64]，reuse=0，stale_handle_rejected'),
        ('lifecycle-range.json', 'int4range', 'blocked_hole=[33,64]，reuse=0，stale_handle_rejected'),
        ('placement.json', 'lo/hi（v0）', 'address_start=0，narrow_start=96'),
        ('placement-range.json', 'int4range', 'address_start=0，narrow_start=96'),
        ('traffic.json', 'lo/hi（v0）', 'switch flint→mica epoch2，两链 reconcile 零丢失'),
        ('traffic-range.json', 'int4range', 'switch mica→flint epoch3，两链 reconcile 零丢失'),
    ]
    for fname, dialect, note in rehe_rows:
        p = rehe / fname
        if not p.exists():
            lines.append(f'| {fname} | {dialect} | 缺失 | — | ⚠️ |')
            continue
        try:
            data = json.loads(p.read_text().strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            data = {}
        p99 = data.get('p99_ms', '—')
        ok = True
        if fname.startswith('traffic'):
            ok = data.get('unexpected_first_failures') == 0 and data.get('p99_ms', 999) <= 250
            note = (f"requests={data.get('requests')}，失败={data.get('unexpected_first_failures')}，"
                    f"overlap shelf/deep="
                    f"{data.get('at_switch', {}).get('shelf', {}).get('overlapped_request')}/"
                    f"{data.get('at_switch', {}).get('deep', {}).get('overlapped_request')}")
        elif fname.startswith('lifecycle'):
            ok = data.get('blocked_hole') == [33, 64] and data.get('stale_handle_rejected') is True
        else:
            ok = data.get('address_start') == 0 and data.get('narrow_start') == 96
        lines.append(f'| `{fname}` | {dialect} | {note} | {p99} | {"✅" if ok else "❌"} |')
    lines.append('')
    lines.append('## 8. 总闸门')
    lines.append('')
    for gate, ok in summary['gates'].items():
        lines.append(f'- {"✅" if ok else "❌"} `{gate}`')
    lines.append('')
    lines.append(f'**overall_pass = {summary["overall_pass"]}**')
    (EVIDENCE / 'REPORT.md').write_text('\n'.join(lines) + '\n')


PARITY = 'extents_span_parity_check'
OVERLAP = 'extents_live_no_overlap_excl'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    sub.add_parser('seed')
    sub.add_parser('baseline')
    p_b = sub.add_parser('battery')
    p_b.add_argument('--phase', required=True, choices=['after-new', 'after-rollback', 'final'])
    p_l = sub.add_parser('load')
    p_l.add_argument('--sustain', type=float, default=10.0)
    sub.add_parser('finalize-load')
    p_c = sub.add_parser('chain-snapshot')
    p_c.add_argument('--site', required=True, choices=list(SITES))
    p_c.add_argument('--label', required=True)
    p_d = sub.add_parser('chain-diff')
    p_d.add_argument('--site', required=True, choices=list(SITES))
    p_d.add_argument('--a', required=True)
    p_d.add_argument('--b', required=True)
    sub.add_parser('verify')
    args = parser.parse_args(argv)
    if args.cmd == 'seed':
        seed()
    elif args.cmd == 'baseline':
        baseline()
    elif args.cmd == 'battery':
        battery_phase(args.phase)
    elif args.cmd == 'load':
        load_session(args.sustain)
    elif args.cmd == 'finalize-load':
        finalize_load()
    elif args.cmd == 'chain-snapshot':
        print(json.dumps(chain_snapshot(args.site, args.label), ensure_ascii=False)[:2000])
    elif args.cmd == 'chain-diff':
        print(json.dumps(diff_chain(args.site, args.a, args.b), ensure_ascii=False, indent=2))
    elif args.cmd == 'verify':
        verify()


if __name__ == '__main__':
    main()
