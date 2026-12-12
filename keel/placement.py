from .errors import Rejected
from .geometry import gaps


def choose(gaps, length, alignment, policy):
    fits = [gap for gap in gaps if gap.room(alignment) >= length]
    if not fits:
        raise Rejected('no_aligned_extent')
    if policy == 'narrow':
        selected = min(fits, key=lambda gap: (gap.length, gap.lo))
    elif policy == 'address':
        selected = fits[0]
    else:
        raise ValueError(f'unknown placement policy: {policy}')
    lo = selected.aligned(alignment)
    return lo, lo + length


def _pieces(free, keep):
    """Free ranges with an optional kept window cut out of them."""
    if keep is None:
        return [(gap.lo, gap.hi) for gap in free]
    pieces = []
    for gap in free:
        if keep[1] <= gap.lo or keep[0] >= gap.hi:
            pieces.append((gap.lo, gap.hi))
            continue
        if gap.lo < keep[0]:
            pieces.append((gap.lo, keep[0]))
        if keep[1] < gap.hi:
            pieces.append((keep[1], gap.hi))
    return pieces


def _seat(pieces, requests, alignment):
    """Seat every request wholly inside one free piece, each aligned on its own."""
    ordered = sorted(requests, key=lambda item: (-item['length'], -item['alignment']))

    def walk(index, pieces, seated):
        if index == len(ordered):
            return seated
        item = ordered[index]
        step = max(item['alignment'], alignment)
        ranked = sorted(pieces, key=lambda piece: (piece[1] - piece[0], piece[0]))
        for position, (lo, hi) in enumerate(ranked):
            start = ((lo + step - 1) // step) * step
            if start + item['length'] > hi:
                continue
            rest = ranked[:position] + ranked[position + 1:]
            if start > lo:
                rest.append((lo, start))
            if start + item['length'] < hi:
                rest.append((start + item['length'], hi))
            seated.append((item, start))
            found = walk(index + 1, rest, seated)
            if found is not None:
                return found
            seated.pop()
        return None

    return walk(0, list(pieces), [])


def windows(free, length, alignment):
    """Aligned contiguous windows of `length` that one gap can still hold."""
    if length < 1:
        return []
    found = []
    for gap in free:
        if gap.room(alignment) < length:
            continue
        start = gap.aligned(alignment)
        found.append((start, start + length))
        latest = (gap.hi // alignment) * alignment - length
        if latest >= start + alignment and latest != start:
            found.append((latest, latest + length))
    return found


def carve(extents, capacity, requests, alignment, keep=0, preferred=None):
    """Seat a whole group from one free snapshot, leaving a run for the next shift.

    Every member gets its own aligned extent inside one gap; the batch is one
    order, so no member is ever seated half-way. The group packs into the
    narrowest gap that holds all of it, and a contiguous aligned window of
    `keep` length stays whole beside the group for the next shift's long probe.
    The window the caller confirmed (`preferred`) is honoured whenever it fits,
    otherwise the kept window is chosen together with the seating. If no gap can
    hold the whole group the batch is rejected before any change is made.
    Returns (seated, kept_window); kept_window is None when keep is 0.
    """
    free = list(gaps(extents, capacity))
    seats = [tuple(window) for window in windows(free, keep, alignment)] if keep else [None]
    if preferred is not None and tuple(preferred) not in seats:
        seats.insert(0, tuple(preferred))
    best = None
    for window in seats:
        if window is not None and not any(gap.lo <= window[0] and window[1] <= gap.hi for gap in free):
            continue
        pieces = _pieces(free, window)
        rank = sorted(pieces, key=lambda piece: (piece[1] - piece[0], piece[0]))
        for lo, hi in rank:
            if best is not None and hi - lo >= best[0]:
                break
            seated = _seat([(lo, hi)] + [piece for piece in pieces if piece != (lo, hi)],
                           requests, alignment)
            if seated is not None:
                best = (hi - lo, seated, window)
                break
    if best is not None:
        return best[1], best[2]
    seated = _seat(_pieces(free, None), requests, alignment)
    if seated is not None:
        return seated, None
    raise Rejected('no_group_extent')


def forecast(free, keep, alignment, preferred=None):
    """Which contiguous aligned run the next shift can still claim."""
    candidates = windows(free, keep, alignment)
    if preferred is not None:
        exact = [window for window in candidates if window == tuple(preferred)]
        if exact:
            return exact[0]
    if not candidates:
        return None
    return min(candidates, key=lambda window: (window[0], window[1]))
