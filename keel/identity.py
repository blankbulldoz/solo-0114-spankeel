import hashlib
import json


def pack(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(pack(value).encode()).hexdigest()


def fingerprint(action, payload):
    return digest({'action': action, 'payload': payload})
