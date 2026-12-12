from .errors import Rejected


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
