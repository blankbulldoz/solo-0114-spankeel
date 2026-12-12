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


def span(free, lo, hi, alignment):
    """Whether free address range [lo, hi) lies wholly inside one gap and is aligned."""
    if lo % alignment:
        return False
    return any(gap.lo <= lo and hi <= gap.hi for gap in free)
