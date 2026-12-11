from . import extent_store, journal, maintenance
from .config import SITES
from .db import databases
from .identity import digest


def snapshot(site, pool):
    with databases.connection(site, snapshot=True) as store:
        tip = journal.tip(store, pool)
        upkeep = {'faults': maintenance.faults(store, pool),
                  'releases': maintenance.releases(store, pool)}
        return {'sequence': tip['sequence'], 'journal_digest': tip['digest'], 'replays': tip['replays'],
                'extent_digest': digest(extent_store.live(store, pool)),
                'maintenance_digest': digest(upkeep)}


def compare(state):
    sides = {site: snapshot(site, state['pool']) for site in SITES}
    left, right = sides.values()
    differences = [field for field in ('sequence', 'journal_digest', 'extent_digest', 'maintenance_digest')
                   if left[field] != right[field]]
    return {'replicas': sides, 'matched': not differences, 'differences': differences}
