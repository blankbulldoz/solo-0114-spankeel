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


@router.post('/group')
def group(pool: str, args: contracts.Group):
    return perform(pool, 'group', args)


@router.post('/forecast')
def forecast(pool: str, args: contracts.Forecast):
    body = args.model_dump()
    return views.forecast(pool, body['probes'], body['alignment'], body['keep_length'], body['preferred_lo'])


@router.post('/sweep')
def sweep(pool: str, args: contracts.Sweep):
    return perform(pool, 'sweep', args)


@router.post('/grips/{action}')
def change(pool: str, action: Literal['confirm', 'cancel', 'release'], args: contracts.Change):
    return perform(pool, action, args)


@router.get('/layout')
def layout(pool: str, alignment: int = Query(16, ge=1, le=1024)):
    if alignment & (alignment - 1):
        raise Rejected('invalid_alignment', 422)
    return views.layout(pool, alignment)


@router.get('/receipts/{request}')
def receipt(pool: str, request: str):
    return views.receipt(pool, request)
