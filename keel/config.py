import os

SITES = ('flint', 'mica')
STREAM = 'keel:extents'
GROUP = 'kiln'


def dsn(name):
    return os.environ[f'KEEL_{name.upper()}']


def opposite(site):
    a, b = SITES
    if site == a:
        return b
    if site == b:
        return a
    raise ValueError(f'unknown site: {site}')
