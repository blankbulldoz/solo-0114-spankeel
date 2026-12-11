from contextlib import contextmanager
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import SITES, dsn


class Databases:
    def __init__(self):
        self.pools = {}

    def open(self, initialize=False):
        for name in ('control', *SITES):
            self.pools[name] = ConnectionPool(dsn(name), min_size=1, max_size=16,
                kwargs={'row_factory': dict_row, 'connect_timeout': 3}, timeout=4, open=False)
            self.pools[name].open(wait=True, timeout=10)
            if initialize:
                schema = 'control' if name == 'control' else 'storage'
                with self.connection(name) as conn:
                    conn.execute(Path(f'sql/{schema}.sql').read_text())

    def close(self):
        for pool in self.pools.values():
            pool.close()

    @contextmanager
    def connection(self, name, *, snapshot=False):
        with self.pools[name].connection() as conn:
            if snapshot:
                conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
            yield conn


databases = Databases()
