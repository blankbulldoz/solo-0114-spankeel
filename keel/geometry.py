from dataclasses import dataclass


@dataclass(frozen=True)
class Gap:
    lo: int
    hi: int

    @property
    def length(self):
        return self.hi - self.lo

    def aligned(self, alignment):
        return ((self.lo + alignment - 1) // alignment) * alignment

    def room(self, alignment):
        return max(0, self.hi - self.aligned(alignment))


def gaps(extents, capacity):
    cursor = 0
    for extent in extents:
        lo, hi = extent['lo'], extent['hi']
        if not cursor <= lo < hi <= capacity:
            raise ValueError('overlap or extent outside pool')
        if lo != cursor:
            yield Gap(cursor, lo)
        cursor = hi
    if cursor < capacity:
        yield Gap(cursor, capacity)


def clip(gaps_iter, windows):
    """Remove every clearance window half-open range from the available gaps."""
    for gap in gaps_iter:
        pieces = [gap]
        for window in windows:
            lo, hi = max(gap.lo, window['lo']), min(gap.hi, window['hi'])
            if lo >= hi:
                continue
            pieces = [piece for piece in pieces
                     for piece in (Gap(piece.lo, lo), Gap(hi, piece.hi)) if piece.length]
        yield from pieces


def guarded_ranges(windows):
    """Window ranges minus the portions already vacated by released holders."""
    for window in windows:
        cursor = window['lo']
        for piece in sorted(tuple(p) for p in window.get('vacated', [])):
            vac_lo, vac_hi = max(cursor, piece[0]), min(window['hi'], piece[1])
            if vac_lo >= vac_hi:
                continue
            if vac_lo > cursor:
                yield {'lo': cursor, 'hi': vac_lo}
            cursor = vac_hi
        if cursor < window['hi']:
            yield {'lo': cursor, 'hi': window['hi']}


def guarded_clip(gaps_iter, windows):
    """Block only window portions that have never been vacated inside the window."""
    yield from clip(gaps_iter, list(guarded_ranges(windows)))
