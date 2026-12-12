from contextlib import contextmanager


class PoolTimeout(Exception):
    pass


class ConnectionPool:
    def __init__(self, *args, **kwargs):
        pass

    def open(self, *args, **kwargs):
        pass

    def close(self):
        pass

    @contextmanager
    def connection(self):
        yield None
