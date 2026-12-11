"""Database engine initialization with graceful degradation.

If ALGORITHM_RUNTIME_DATABASE_URL is not set or the connection fails,
all operations silently no-op so algorithm services continue normally.
"""
from __future__ import annotations

import logging
import os
from typing import AsyncGenerator

logger = logging.getLogger(__name__)

_engine = None
_async_session_factory = None
_db_available = False


def _init_engine() -> None:
    global _engine, _async_session_factory, _db_available

    db_url = os.getenv("RICE_ALGORITHMS_DATABASE_URL",
                os.getenv("ALGORITHM_RUNTIME_DATABASE_URL", "")).strip()
    if not db_url:
        logger.debug("RICE_ALGORITHMS_DATABASE_URL not set — runtime DB disabled")
        return

    try:
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

        _engine = create_async_engine(
            db_url,
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=10,
            echo=False,
        )
        _async_session_factory = async_sessionmaker(
            _engine, class_=AsyncSession, expire_on_commit=False
        )
        _db_available = True
        logger.info("Algorithm runtime DB engine initialized")
    except Exception as exc:
        logger.warning("Failed to initialize algorithm runtime DB engine: %s", exc)
        _db_available = False


_init_engine()


def is_db_available() -> bool:
    return _db_available


async def get_session() -> AsyncGenerator:
    """Yield an AsyncSession; caller must handle the case where DB is unavailable."""
    if not _db_available or _async_session_factory is None:
        return

    from sqlalchemy.ext.asyncio import AsyncSession

    async with _async_session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def create_tables() -> None:
    """Create legacy flat tables. Safe to call on startup."""
    if not _db_available or _engine is None:
        return
    try:
        from .models import Base

        async with _engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("Algorithm runtime DB tables ensured")
    except Exception as exc:
        logger.warning("Failed to create algorithm runtime DB tables: %s", exc)


async def create_alg_tables() -> None:
    """Create alg.* schema tables (PostgreSQL). Safe to call on startup; skips if unavailable."""
    if not _db_available or _engine is None:
        return
    try:
        import sqlalchemy
        from .models import AlgBase

        async with _engine.begin() as conn:
            await conn.execute(sqlalchemy.text("CREATE SCHEMA IF NOT EXISTS alg"))
            await conn.run_sync(AlgBase.metadata.create_all)
        logger.info("alg.* tables ensured")
    except Exception as exc:
        logger.warning("Failed to create alg.* tables: %s", exc)

