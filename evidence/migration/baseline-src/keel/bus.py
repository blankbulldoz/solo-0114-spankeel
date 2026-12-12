import json

from redis import Redis
from redis.exceptions import ResponseError

from .config import GROUP, STREAM, dsn
from .identity import pack


def connect():
    return Redis.from_url(dsn('redis'), decode_responses=True, socket_connect_timeout=2, socket_timeout=3)


def prepare(client):
    try:
        client.xgroup_create(STREAM, GROUP, id='0-0', mkstream=True)
    except ResponseError as exc:
        if 'BUSYGROUP' not in str(exc):
            raise


def batches(client, position):
    block = 40 if position == '>' else None
    for _, entries in client.xreadgroup(GROUP, 'mirror', {STREAM: position}, count=64, block=block):
        for message, data in entries:
            yield message, json.loads(data['event'])


def replay(event):
    with connect() as client:
        return client.xadd(STREAM, {'event': pack(event)})
