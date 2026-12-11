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


@router.post('/faults')
def report_fault(pool: str, args: contracts.FaultReport):
    return perform(pool, 'fault', args)


@router.post('/retests')
def file_retest(pool: str, args: contracts.Retest):
    return perform(pool, 'retest', args)


@router.post('/grips/{action}')
def change(pool: str, action: Literal['confirm', 'cancel', 'release'], args: contracts.Change):
    return perform(pool, action, args)


@router.get('/layout')
def layout(pool: str, alignment: int = Query(16, ge=1, le=1024)):
    if alignment & (alignment - 1):
        raise Rejected('invalid_alignment', 422)
    return views.layout(pool, alignment)


@router.get('/isolation')
def isolation(pool: str):
    return views.isolation(pool)


@router.get('/receipts/{request}')
def receipt(pool: str, request: str):
    return views.receipt(pool, request)
