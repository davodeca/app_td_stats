"""SQLAlchemy engine and session. PostgreSQL only (see config.normalise_database_url)."""
from __future__ import annotations

from functools import lru_cache
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings, normalise_database_url


class Base(DeclarativeBase):
    pass


@lru_cache
def get_engine() -> Engine:
    url = normalise_database_url(get_settings().database_url)
    # pool_pre_ping: free Postgres hosts (Neon) suspend when idle and drop
    # connections; a ping before use turns that into a reconnect, not a 500.
    # connect_timeout: an unreachable database must fail in seconds with a clear
    # error, not leave every request hanging.
    # prepare_threshold=None: no server-side prepared statements. Neon and
    # Supabase hand out *pooled* connection strings (PgBouncer, transaction
    # mode) by default, where prepared statements fail at random with
    # "prepared statement does not exist". Off, both pooled and direct URLs work.
    return create_engine(
        url, pool_pre_ping=True, pool_size=3, max_overflow=2,
        connect_args={"connect_timeout": 15, "prepare_threshold": None},
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def new_session() -> Session:
    return _session_factory()()


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request."""
    db = new_session()
    try:
        yield db
    finally:
        db.close()
