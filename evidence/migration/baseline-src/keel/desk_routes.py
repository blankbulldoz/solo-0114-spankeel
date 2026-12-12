from fastapi import APIRouter, Query

from . import contracts, handoff, inspection, replay, settings

router = APIRouter(prefix='/api')


@router.get('/desk')
def desk():
    return inspection.desk()


@router.get('/pools/{pool}/compare')
def compare(pool: str):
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


@router.get('/pools/{pool}/replicas/{site}/events')
def events(pool: str, site: contracts.Site, after: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return inspection.events(pool, site, after, limit)
