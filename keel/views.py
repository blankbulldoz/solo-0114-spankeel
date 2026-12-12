from . import controls, extent_store, journal
from .db import databases
from .errors import Rejected
from .geometry import gaps, span
from .identity import digest
from .placement import carve, forecast as plan_forecast, windows


def overview(conn, pool, capacity, alignment):
    extents = extent_store.live(conn, pool)
    available = list(gaps(extents, capacity))
    return {'extents': extents,
            'gaps': [{'lo': gap.lo, 'hi': gap.hi, 'aligned_room': gap.room(alignment)} for gap in available],
            'free': sum(gap.length for gap in available),
            'largest_aligned': max((gap.room(alignment) for gap in available), default=0),
            'extent_digest': digest(extents)}


def forecast(pool, probes, alignment, keep_length, preferred_lo):
    """Recompute from this snapshot which next-shift run survives, and where a
    whole group would seat if it were taken now."""
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active'], snapshot=True) as store:
            head = journal.tip(store, pool)
            free = list(gaps(extent_store.live(store, pool), state['capacity']))
            preferred = ((preferred_lo, preferred_lo + keep_length)
                         if preferred_lo is not None and keep_length else None)
            run = plan_forecast(free, keep_length, alignment, preferred) if keep_length else None
            largest = max((gap.room(alignment) for gap in free), default=0)
            requests = sorted(({'length': probe['length'], 'alignment': probe['alignment']}
                               for probe in probes), key=lambda item: (-item['length'], -item['alignment']))
            try:
                seated, kept = carve(extent_store.live(store, pool), state['capacity'], requests,
                                     alignment, keep=keep_length, preferred=preferred)
            except Rejected:
                seated = kept = None
            return {**state, 'alignment': alignment, 'sequence': head['sequence'],
                    'free': sum(gap.length for gap in free), 'largest_aligned': largest,
                    'keep_length': keep_length, 'probe_count': len(probes),
                    'windows': [{'lo': window[0], 'hi': window[1]}
                                for window in windows(free, keep_length, alignment)],
                    'forecast': ({'lo': run[0], 'hi': run[1], 'survives': True,
                                  'aligned': run[0] % alignment == 0,
                                  'inside_one_gap': span(free, run[0], run[1], alignment)}
                                 if run else {'survives': False, 'reason': 'no_aligned_window'}),
                    'group': ({'fits': True, 'kept': list(kept) if kept else None,
                               'members': [{'lo': lo, 'hi': lo + item['length']}
                                           for item, lo in seated]}
                              if seated is not None else
                              {'fits': False, 'reason': 'no_group_extent'})}


def layout(pool, alignment):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active'], snapshot=True) as store:
            head = journal.tip(store, pool)
            return {**state, 'alignment': alignment, 'sequence': head['sequence'],
                    **overview(store, pool, state['capacity'], alignment)}


def receipt(pool, request):
    with databases.connection('control') as control:
        state = controls.get(control, pool)
        with databases.connection(state['active']) as store:
            row = journal.by_request(store, pool, request)
            if not row:
                raise Rejected('unknown_request', 404)
            return row['body']['receipt']
