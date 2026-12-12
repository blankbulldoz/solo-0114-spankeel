"""Rehearsal for in-place shortening with adjacent tail bookings.

Two rounds reuse the same pool layout and the same shorten operation; only the
difference between an accepted neighbor appointment and no appointment changes.
A handoff window interleaves acceptance, a third-party reserve and expiry
cleanup across a site switch. The closing drill replays 32 paired shorten/
claim cycles and holds the p99 to the 250 ms production budget.
"""
from math import ceil
from time import perf_counter_ns, sleep

from .client import expect, request, token, until
from .workloads import change, convergence, reserve, setting


def _switch(base, epoch):
    status, response = request(f'{base}/switch', {'epoch': epoch})
    if status == 409 and response.get('error') == 'replicas_differ':
        return None
    if status != 200:
        raise RuntimeError(f'unexpected switch response: {status} {response}')
    return response


def _two_rounds(base):
    rounds = {}
    for accepted in (True, False):
        owner_a, owner_b = token('probe-a'), token('probe-b')
        # Same layout in both rounds: two adjacent 128-unit confirmed probes.
        _, first = reserve(base, owner_a, 128, 1)
        _, second = reserve(base, owner_b, 128, 1)
        front, back = first['changes'][0], second['changes'][0]
        assert [front['lo'], front['hi'], back['lo'], back['hi']] == [0, 128, 128, 256]
        change(base, 'confirm', front)
        change(base, 'confirm', back)

        # The same shorten operation; only the appointment differs.
        payload = {'request': token('shorten'), 'owner': owner_a, 'grip': front['grip'],
                   'keep': 96}
        appt_request = token('appt')
        if accepted:
            payload['booking'] = {'request': appt_request, 'owner': owner_b,
                                  'length': 16, 'alignment': 16, 'hold_seconds': 30}
        shortened = expect(f'{base}/shorten', payload)
        changed = shortened['changes'][0]
        assert changed['grip'] == front['grip'] and [changed['lo'], changed['hi']] == [0, 96]

        layout = expect(f'{base}/layout?alignment=16')
        assert [(row['grip'], row['lo'], row['hi']) for row in layout['extents']] == \
            [(front['grip'], 0, 96), (back['grip'], 128, 256)], layout
        if accepted:
            # The booked segment stays occupied; only the rest of the tail is free.
            assert any(gap['lo'] == 112 and gap['hi'] == 128 for gap in layout['gaps'])
        else:
            assert any(gap['lo'] == 96 and gap['hi'] == 128 for gap in layout['gaps'])

        if accepted:
            assert [(row['lo'], row['hi']) for row in layout['bookings']] == [(96, 112)]
            appointment = expect(f'{base}/bookings/{appt_request}')
            assert appointment['owner'] == owner_b and [appointment['lo'],
                                                        appointment['hi']] == [96, 112]
            claimed = expect(f'{base}/claim', {'request': token('claim'),
                                               'owner': owner_b, 'booking': appt_request})
            held = claimed['changes'][0]
            assert [held['lo'], held['hi']] == [96, 112] and held['grip'] != front['grip']
            rounds[str(accepted)] = {'booked': [96, 112], 'claim_sequence': claimed['sequence'],
                                     'deadline_ms': appointment['deadline']}
            change(base, 'cancel', held)
        else:
            assert layout['bookings'] == []
            normal = expect(f'{base}/reserve', {'request': token('normal'), 'owner': token('late'),
                                                'length': 16, 'alignment': 16,
                                                'hold_seconds': 30})
            assert [normal['changes'][0]['lo'], normal['changes'][0]['hi']] == [96, 112]
            # A late old agreement cannot flip the ordinary reservation.
            expect(f'{base}/claim', {'request': token('late-claim'), 'owner': owner_b,
                                     'booking': token('never-booked')},
                   status=404, code='unknown_booking')
            winner = expect(f'{base}/layout')['extents']
            assert any(row['grip'] == normal['changes'][0]['grip']
                       and [row['lo'], row['hi']] == [96, 112] for row in winner)
            rounds[str(accepted)] = {'ordinary_reserve': [96, 112],
                                     'late_agreement_rejected': True}
            change(base, 'cancel', normal['changes'][0])

        change(base, 'release', {'grip': front['grip'], 'owner': owner_a})
        change(base, 'release', back)
    return rounds


def _handoff_window(base):
    layout = expect(f'{base}/layout')
    epoch = layout['epoch']
    owner_a, owner_b = token('probe-a'), token('probe-b')
    _, reserved = reserve(base, owner_a, 256, 1)
    front = reserved['changes'][0]
    change(base, 'confirm', front)
    appt_request = token('appt-switch')
    accepted = expect(f'{base}/shorten',
                      {'request': token('shorten-switch'), 'owner': owner_a,
                       'grip': front['grip'], 'keep': 64,
                       'booking': {'request': appt_request, 'owner': owner_b, 'length': 32,
                                   'alignment': 32, 'hold_seconds': 2}})
    booked = accepted['changes'][1]
    assert [booked['lo'], booked['hi']] == [64, 96]
    until(lambda: convergence(base))

    switched = until(lambda: _switch(base, epoch))
    assert switched['active'] != layout['active']
    until(lambda: convergence(base))

    # On the new active site: a third party cannot take the promised tail.
    third = expect(f'{base}/reserve', {'request': token('third'), 'owner': token('third'),
                                       'length': 32, 'alignment': 32, 'hold_seconds': 30})
    assert [third['changes'][0]['lo'], third['changes'][0]['hi']] != [64, 96]
    # The original shorten request still returns its original receipt
    # (old site and old sequence) after the switch.
    receipt = expect(f'{base}/receipts/{accepted["request"]}')
    assert receipt['sequence'] == accepted['sequence'] and receipt['site'] == layout['active']

    # The claim deadline can expire inside the handoff window; cleanup is bounded.
    sleep(2.1)
    swept = expect(f'{base}/sweep', {'request': token('sweep'), 'limit': 8})
    voided = [row for row in swept['changes'] if row.get('phase') == 'voided']
    assert len(voided) == 1 and [voided[0]['lo'], voided[0]['hi']] == [64, 96], swept
    expect(f'{base}/claim', {'request': token('late-claim'), 'owner': owner_b,
                             'booking': appt_request}, status=409, code='booking_elapsed')
    reused = expect(f'{base}/reserve', {'request': token('reuse'), 'owner': token('reuse'),
                                        'length': 32, 'alignment': 32, 'hold_seconds': 30})
    assert [reused['changes'][0]['lo'], reused['changes'][0]['hi']] == [64, 96]

    # Return the pool to its original active site for later drill steps.
    until(lambda: convergence(base))
    switched_back = until(lambda: _switch(base, switched['epoch']))
    assert switched_back['active'] == layout['active']
    change(base, 'cancel', third['changes'][0])
    change(base, 'cancel', reused['changes'][0])
    change(base, 'release', {'grip': front['grip'], 'owner': owner_a})
    return {'from': layout['active'], 'to': switched['active'],
            'receipt_sequence': receipt['sequence'], 'voided': [64, 96],
            'reused': [reused['changes'][0]['lo'], reused['changes'][0]['hi']]}


def _paired_drill(base):
    owner_a, owner_b = token('drill-a'), token('drill-b')
    _, reserved = reserve(base, owner_a, 3072, 1, 60)
    front = reserved['changes'][0]
    change(base, 'confirm', front)
    samples, claimed_ranges = [], []
    for index in range(32):
        appt_request = token(f'appt-{index}')
        started = perf_counter_ns()
        shortened = expect(f'{base}/shorten',
                           {'request': token(f'shorten-{index}'), 'owner': owner_a,
                            'grip': front['grip'], 'keep': 3072 - (index + 1) * 64,
                            'booking': {'request': appt_request, 'owner': owner_b,
                                        'length': 32, 'alignment': 32, 'hold_seconds': 60}})
        claim = expect(f'{base}/claim', {'request': token(f'claim-{index}'),
                                         'owner': owner_b, 'booking': appt_request})
        samples.append(perf_counter_ns() - started)
        held = claim['changes'][0]
        claimed_ranges.append((held['lo'], held['hi']))
        assert shortened['changes'][0]['grip'] == front['grip']
        change(base, 'cancel', held)
    latencies = sorted(value / 1_000_000 for value in samples)
    p99 = round(latencies[ceil(.99 * len(latencies)) - 1], 2)
    assert p99 <= 250, latencies
    assert len(claimed_ranges) == len(set(claimed_ranges)) == 32
    change(base, 'release', {'grip': front['grip'], 'owner': owner_a})
    return {'pairs': 32, 'p99_ms': p99, 'budget_ms': 250,
            'distinct_claims': len(set(claimed_ranges))}


def run():
    base = '/pools/shelf'
    initial = expect(f'{base}/layout')
    if initial['extents'] or initial['bookings']:
        raise RuntimeError('handoffs rehearsal requires a pool without live extents')
    if initial['policy'] != 'address':
        setting(base, policy='address')
    rounds = _two_rounds(base)
    until(lambda: convergence(base))
    handoff = _handoff_window(base)
    drill = _paired_drill(base)
    until(lambda: convergence(base))
    return {'rounds': rounds, 'handoff_window': handoff, 'paired_drill': drill,
            'p99_budget_held': drill['p99_ms'] <= 250}
