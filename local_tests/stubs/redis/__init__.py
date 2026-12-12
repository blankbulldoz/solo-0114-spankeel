class RedisError(Exception):
    pass


class ResponseError(Exception):
    pass


class Redis:
    @classmethod
    def from_url(cls, *args, **kwargs):
        return cls()
