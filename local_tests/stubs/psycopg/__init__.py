from .sql import SQL, Identifier, OperationalError, Rejected  # noqa: F401


class Jsonb:
    def __init__(self, value):
        self.value = value
