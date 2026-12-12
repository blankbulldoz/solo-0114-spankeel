import logging
import time

import psycopg
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError

from . import bus, bookings, controls, outbox, replica
from .config import GROUP, SITES, STREAM
from .db import databases


def deliver(client, position):
    count = 0
    for message, event in bus.batches(client, position):
        replica.apply(event)
        client.xack(STREAM, GROUP, message)
        count += 1
    return count


def book(pools):
    """Give open bookings a chance to fire after each delivered batch; the loop never blocks on them."""
    for pool in pools:
        try:
            bookings.attempt(pool)
        except psycopg.OperationalError:
            raise
        except Exception:
            logging.exception('booking pass failed for %s', pool)


def run():
    databases.open()
    try:
        with bus.connect() as client:
            bus.prepare(client)
            while True:
                try:
                    with databases.connection('control') as control:
                        enabled = [row['pool'] for row in controls.pools(control) if not row['paused']]
                        all_pools = [row['pool'] for row in controls.pools(control)]
                    for site in SITES:
                        outbox.publish(client, STREAM, site, enabled)
                    if not deliver(client, '0'):
                        deliver(client, '>')
                    book(all_pools)
                except (psycopg.OperationalError, PoolTimeout, RedisError):
                    logging.exception('transport unavailable, retrying pending events')
                    time.sleep(0.25)
    finally:
        databases.close()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    run()
