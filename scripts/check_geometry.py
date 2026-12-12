"""Unit-level checks for clearance window geometry (no services required)."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from keel.geometry import clip, gaps, guarded_clip, guarded_ranges


def main():
    extents = [{'lo': 128, 'hi': 160, 'alignment': 32}]
    free = list(gaps(extents, 4096))
    window = {'lo': 96, 'hi': 160, 'vacated': []}

    # Fully registered window blocks its full range.
    blocked = list(clip(gaps(extents, 4096), [window]))
    assert all(g.hi <= 96 or g.lo >= 160 for g in blocked), blocked

    # After [96,128) is vacated only [128,160) stays guarded.
    partially = {'lo': 96, 'hi': 160, 'vacated': [[96, 128]]}
    guarded = list(guarded_ranges([partially]))
    assert guarded == [{'lo': 128, 'hi': 160}], guarded
    reused = list(guarded_clip(gaps(extents, 4096), [partially]))
    assert any(g.lo <= 96 and g.hi >= 128 for g in reused), reused
    assert all(not (g.lo < 160 and g.hi > 128) for g in reused), reused

    # Fully vacated window blocks nothing beyond the real extent at [128,160).
    opened = list(guarded_clip(gaps(extents, 4096),
                               [{'lo': 96, 'hi': 160, 'vacated': [[96, 160]]}]))
    assert any(g.lo <= 96 and g.hi >= 128 for g in opened), opened
    assert all(not (g.lo < 160 and g.hi > 128) for g in opened), opened

    # Multiple disjoint vacated pieces merge correctly.
    multi = list(guarded_ranges([{'lo': 0, 'hi': 100, 'vacated': [[0, 30], [40, 60]]}]))
    assert multi == [{'lo': 30, 'hi': 40}, {'lo': 60, 'hi': 100}], multi

    # Out-of-window and unsorted vacated pieces are tolerated.
    messy = list(guarded_ranges([{'lo': 10, 'hi': 50, 'vacated': [[0, 20], [40, 99]]}]))
    assert messy == [{'lo': 20, 'hi': 40}], messy

    # Empty window list leaves gaps untouched.
    assert list(guarded_clip(iter(free), [])) == free
    print('geometry checks passed')


if __name__ == '__main__':
    sys.exit(main())
