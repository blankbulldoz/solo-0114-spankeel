from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError
from psycopg_pool import PoolTimeout
from redis.exceptions import RedisError

from . import data_routes, desk_routes
from .config import SITES
from .db import databases
from .errors import Rejected
from .lifecycle import lifespan

app = FastAPI(title='尺隙 · Spankeel', lifespan=lifespan)
app.include_router(data_routes.router)
app.include_router(desk_routes.router)
app.mount('/ui', StaticFiles(directory='web'), name='ui')


@app.exception_handler(Rejected)
def rejected(_req: Request, exc: Rejected):
    return JSONResponse({'error': exc.code, **exc.details}, status_code=exc.status)


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
@app.exception_handler(RedisError)
def unavailable(_req, _exc):
    return JSONResponse({'error': 'dependency_unavailable'}, status_code=503)


@app.get('/health')
def health():
    for site in ('control', *SITES):
        with databases.connection(site) as conn:
            conn.execute('SELECT 1')
    return {'ready': True}


@app.get('/', include_in_schema=False)
def home():
    return FileResponse('web/index.html')
