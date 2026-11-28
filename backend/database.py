"""
database.py — Async SQLAlchemy 2.0 engine + session factory + startup helpers.

Usage:
    from database import get_db, init_db

    @app.on_event("startup")
    async def startup():
        await init_db()

    @app.get("/example")
    async def example(db: AsyncSession = Depends(get_db)):
        ...
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config import get_settings
from models import Base, PolicyModel

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    """Return (and lazily create) the shared async engine."""
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            echo=False,         # Set True to log SQL for debugging
            future=True,
            # SQLite connection arguments for async safety
            connect_args={"check_same_thread": False},
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """Return (and lazily create) the shared session factory."""
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
            autocommit=False,
        )
    return _session_factory


async def init_db() -> None:
    """
    Create all tables (idempotent) and seed the singleton policy row if absent.
    Called once at application startup.
    """
    engine = get_engine()
    settings = get_settings()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        logger.info("Database tables ensured.")

    # Seed the policy singleton (id=1) if it doesn't exist yet.
    async with get_session_factory()() as session:
        existing = await session.get(PolicyModel, 1)
        if existing is None:
            default_weights = settings.category_weights
            policy = PolicyModel(
                id=1,
                production_lock=True,   # always locked; server rejects attempts to unset
                min_score=settings.policy_min_score,
                low_threshold=settings.policy_low_threshold,
                high_threshold=settings.policy_high_threshold,
                category_weights=json.dumps(default_weights),
            )
            session.add(policy)
            await session.commit()
            logger.info("Policy singleton seeded with defaults.")
        else:
            logger.info("Policy singleton already exists (id=1).")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    FastAPI dependency that yields a database session per request.

    Usage:
        async def endpoint(db: AsyncSession = Depends(get_db)):
            ...
    """
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def close_db() -> None:
    """Dispose the engine — called at application shutdown."""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
        logger.info("Database engine disposed.")

