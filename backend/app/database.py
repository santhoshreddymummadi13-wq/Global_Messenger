import os
from collections.abc import Generator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_NAME = "global_messenger_db"
env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(env_path)
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()

database_url = os.getenv("DATABASE_URL")
if not database_url:
    raise RuntimeError(f"DATABASE_URL is not set; configure it in {env_path}")

parsed_url: URL = make_url(database_url)
if parsed_url.drivername in {"postgres", "postgresql"}:
    parsed_url = parsed_url.set(drivername="postgresql+psycopg")
if parsed_url.drivername != "postgresql+psycopg":
    raise RuntimeError("DATABASE_URL must use the PostgreSQL psycopg driver")
if parsed_url.database != DATABASE_NAME:
    raise RuntimeError(f"DATABASE_URL must target the {DATABASE_NAME} database")
if APP_ENV == "production":
    if parsed_url.host in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError(
            "Production DATABASE_URL must use a hosted PostgreSQL server"
        )
    if "sslmode" not in parsed_url.query:
        parsed_url = parsed_url.update_query_dict({"sslmode": "require"})

engine = create_engine(parsed_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
