from contextlib import asynccontextmanager

from .db import databases


@asynccontextmanager
async def lifespan(_app):
    try:
        databases.open(initialize=True)
        yield
    finally:
        databases.close()
