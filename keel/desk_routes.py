from fastapi import APIRouter, Query

from . import bookings, contracts, controls, handoff, inspection, replay, settings
from .db import databases
from .errors import Rejected
from .identity import fingerprint

router = APIRouter(prefix='/api')


@router.get('/desk')
def desk():
    return inspection.desk()


@router.get('/pools/{pool}/compare')
def compare(pool: str):
    bookings.attempt(pool)
    return handoff.inspect(pool)


@router.post('/pools/{pool}/switch')
def switch(pool: str, args: contracts.Switch):
    return handoff.switch(pool, args.epoch)


@router.post('/pools/{pool}/settings')
def update(pool: str, args: contracts.Settings):
    return settings.update(pool, args.revision, args.policy, args.paused)


@router.post('/pools/{pool}/replay')
def repeat(pool: str, args: contracts.Replay):
    return replay.publish(pool, args.sequence)


@router.post('/pools/{pool}/bookings')
def book(pool: str, args: contracts.Booking):
    signature = fingerprint('booking', args.model_dump(exclude={'request'}))
    return bookings.create(pool, args.request, signature, args.after_seconds, args.deadline_seconds, args.note)


@router.get('/pools/{pool}/bookings')
def bookings_for(pool: str, limit: int = Query(20, ge=1, le=100)):
    bookings.attempt(pool)
    with databases.connection('control') as conn:
        controls.get(conn, pool)
        return {'pool': pool, 'bookings': [bookings.public(row) for row in bookings.listing(conn, pool, limit)]}


@router.get('/pools/{pool}/bookings/{number}')
def booking_at(pool: str, number: int):
    bookings.attempt(pool)
    with databases.connection('control') as conn:
        return bookings.public(bookings.get(conn, pool, number))


@router.post('/pools/{pool}/bookings/{number}/cancel')
def cancel_booking(pool: str, number: int, args: contracts.Cancellation):
    with databases.connection('control') as conn:
        row = bookings.get(conn, pool, number)
        if row['request'] != args.request:
            raise Rejected('wrong_booking_request', number=number)
    return bookings.cancel(pool, number, args.reason)


@router.get('/pools/{pool}/replicas/{site}/events')
def events(pool: str, site: contracts.Site, after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return inspection.events(pool, site, after, limit)
