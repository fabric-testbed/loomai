"""Async database engine and session factory."""

from __future__ import annotations

import logging
from typing import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.db.models import Base

logger = logging.getLogger(__name__)

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    future=True,
)

async_session_maker = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields an async DB session."""
    async with async_session_maker() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db() -> None:
    """Create all tables if they don't exist, and migrate schema."""
    logger.info("Initializing database tables")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

        # Migrate: add columns if missing (SQLite create_all won't alter existing tables).
        migrations = [
            ("token_stores", "project_id", "VARCHAR(255)"),
            ("token_stores", "projects_json", "TEXT"),
            ("users", "bastion_login", "VARCHAR(255)"),
            ("servers", "last_busy", "TIMESTAMP"),
            ("servers", "activity_reported", "BOOLEAN"),
        ]
        # Look at what is there and add only what is missing. Blindly running
        # every ALTER and ignoring "already exists" works on SQLite, but on
        # PostgreSQL the first failure aborts the transaction and every later
        # column is silently skipped.
        def _add_missing_columns(sync_conn) -> None:
            from sqlalchemy import inspect, text

            inspector = inspect(sync_conn)
            for table, col, col_type in migrations:
                existing = {c["name"] for c in inspector.get_columns(table)}
                if col in existing:
                    continue
                sync_conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))
                logger.info("Migrated %s: added %s column", table, col)

        # A failure here is raised: the hub would fail on the missing column
        # at the first query anyway, far from the cause.
        await conn.run_sync(_add_missing_columns)

    logger.info("Database tables ready")
