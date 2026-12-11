import json
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

BASE = os.environ.get('KEEL_URL', 'http://gateway:8080')


def token(label):
    return f'{label}-{uuid4().hex}'


def request(path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = Request(f'{BASE}/api{path}', data, {'Content-Type':'application/json'})
    try:
        with urlopen(req, timeout=6) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        with exc:
            return exc.code, json.load(exc)


def expect(path, payload=None, *, status=200, code=None):
    actual, result = request(path, payload)
    if actual != status or (code and result.get('error') != code):
        raise RuntimeError(f'{path}: expected {status} {code}, received {actual} {result}')
    return result


def until(probe, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.025)
    raise RuntimeError(f'condition did not converge within {timeout}s')
