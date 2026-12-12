from typing import Literal

from fastapi import APIRouter, Query

from . import contracts, mutations, views
from .errors import Rejected

router = APIRouter(prefix='/api/pools/{pool}')


def perform(pool, action, args):
    return mutations.write(pool, action, args.request, args.model_dump(exclude={'request'}))


@router.post('/reserve')
def reserve(pool: str, args: contracts.Reservation):
    return perform(pool, 'reserve', args)


@router.post('/sweep')
def sweep(pool: str, args: contracts.Sweep):
    return perform(pool, 'sweep', args)


@router.post('/grips/{action}')
def change(pool: str, action: Literal['confirm', 'cancel', 'release'], args: contracts.Change):
    return perform(pool, action, args)


@router.post('/clearances')
def register(pool: str, args: contracts.Clearance):
    return perform(pool, 'clearance_register', args)


@router.post('/maintenance/{action}')
def maintenance(pool: str, action: Literal['claim', 'conclude'], args: contracts.Maintenance):
    return perform(pool, f'maintenance_{action}' if action == 'claim' else 'clearance_conclude', args)


@router.get('/clearances/{request}')
def clearance(pool: str, request: str):
    return views.clearance(pool, request)


@router.get('/layout')
def layout(pool: str, alignment: int = Query(16, ge=1, le=1024)):
    if alignment & (alignment - 1):
        raise Rejected('invalid_alignment', 422)
    return views.layout(pool, alignment)


@router.get('/receipts/{request}')
def receipt(pool: str, request: str):
    return views.receipt(pool, request)
