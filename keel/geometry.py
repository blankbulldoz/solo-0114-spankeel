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


def subtract(spans, blocked):
    for span in spans:
        cursor = span.lo
        for cut in blocked:
            if cut.hi <= cursor:
                continue
            if cut.lo >= span.hi:
                break
            if cut.lo > cursor:
                yield Gap(cursor, min(cut.lo, span.hi))
            cursor = max(cursor, cut.hi)
            if cursor >= span.hi:
                break
        if cursor < span.hi:
            yield Gap(cursor, span.hi)
