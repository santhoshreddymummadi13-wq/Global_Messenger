import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import models as _models  # noqa: F401  # pylint: disable=unused-import
from .database import APP_ENV, DATABASE_NAME, Base, engine
from .routes.auth import router as auth_router
from .routes.conversations import router as conversations_router
from .routes.internal_delivery import router as internal_delivery_router
from .routes.users import (
    availability_router,
)
from .routes.users import router as users_router
from .services.pubsub_service import pubsub_manager
from .services.rate_limit_service import (
    check_redis_health,
    close_redis_client,
)
from .settings import get_frontend_origins, read_boolean_setting

DATABASE_AUTO_CREATE = read_boolean_setting(
    "DATABASE_AUTO_CREATE",
    default=APP_ENV != "production",
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if DATABASE_AUTO_CREATE:
        Base.metadata.create_all(bind=engine)
    await pubsub_manager.start()
    try:
        yield
    finally:
        await pubsub_manager.stop()
        close_redis_client()


app = FastAPI(title="Global Messenger API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_frontend_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["Authorization", "Content-Type"],
)
app.include_router(auth_router)
app.include_router(users_router)
app.include_router(availability_router)
app.include_router(conversations_router)
app.include_router(internal_delivery_router)
logger = logging.getLogger(__name__)


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/db-health")
def database_health_check() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.exception("Database connectivity check failed")
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unavailable",
                "database": DATABASE_NAME,
                "message": "Check the PostgreSQL service and DATABASE_URL.",
            },
        ) from exc

    return {"status": "connected", "database": DATABASE_NAME}


@app.get("/redis-health")
def redis_health_check() -> dict[str, str]:
    if not check_redis_health():
        raise HTTPException(
            status_code=503,
            detail={
                "status": "unavailable",
                "message": "Check the Redis service and REDIS_URL.",
            },
        )
    return {"status": "connected"}
