from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import models as _models
from .database import APP_ENV, Base, DATABASE_NAME, engine
from .routes.auth import router as auth_router
from .routes.conversations import router as conversations_router
from .routes.internal_delivery import router as internal_delivery_router
from .routes.users import (
    availability_router,
    router as users_router,
)
from .settings import get_frontend_origins


def _read_boolean_setting(name: str, default: bool) -> bool:
    value = os.getenv(name, str(default)).strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    raise RuntimeError(f"{name} must be set to true or false")


DATABASE_AUTO_CREATE = _read_boolean_setting(
    "DATABASE_AUTO_CREATE",
    default=APP_ENV != "production",
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if DATABASE_AUTO_CREATE:
        Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="Global Messenger API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_frontend_origins(),
    allow_credentials=False,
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
