"""PostgreSQL access layer: DB creation + SQLAlchemy async CRUD."""

import logging
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import psycopg
from psycopg import sql
from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .models_db import Config

logger = logging.getLogger(__name__)

_session_factory: async_sessionmaker | None = None


def create_db_if_not_exists(sync_url: str) -> None:
    """Create the PostgreSQL database if it does not exist.

    Table creation and migrations are handled exclusively by Alembic.
    """
    logger.info("Checking database existence")
    parts = urlsplit(sync_url)
    database = parts.path.lstrip("/")
    maintenance_url = urlunsplit(("postgresql", parts.netloc, "/postgres", "", ""))
    with psycopg.connect(maintenance_url, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (database,)
        ).fetchone()
        if not exists:
            logger.info("Database not found, creating")
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
            logger.info("Database created")


def init_db(async_url: str) -> None:
    """Initialise the async engine and session factory."""
    global _session_factory
    # pool_pre_ping: a PostgreSQL restart kills pooled connections, and
    # without it the first query on each one fails.
    engine = create_async_engine(async_url, pool_pre_ping=True)
    _session_factory = async_sessionmaker(engine, expire_on_commit=False)


def get_session() -> AsyncSession:
    """Return a new async session from the factory."""
    return _session_factory()


async def config_create(
    data: dict,
    owner_discord_user_id: str | None = None,
    owner_discord_email: str | None = None,
) -> UUID:
    """Insert a new config row and return its UUID."""
    async with get_session() as session:
        result = await session.execute(
            insert(Config)
            .values(
                data=data,
                owner_discord_user_id=owner_discord_user_id,
                owner_discord_email=owner_discord_email,
            )
            .returning(Config.id)
        )
        await session.commit()
        return result.scalar_one()


async def config_get(config_id: UUID) -> dict | None:
    """Return the config data dict, or None if not found."""
    async with get_session() as session:
        result = await session.execute(
            select(Config.data).where(Config.id == config_id)
        )
        row = result.scalar_one_or_none()
        return dict(row) if row is not None else None


async def config_get_owner(config_id: UUID) -> tuple[bool, str | None]:
    """Return (exists, owner_discord_user_id). owner is None for legacy/unowned rows."""
    async with get_session() as session:
        result = await session.execute(
            select(Config.owner_discord_user_id).where(Config.id == config_id)
        )
        row = result.one_or_none()
        if row is None:
            return False, None
        return True, row[0]


async def config_update(
    config_id: UUID, data: dict, owner_discord_email: str | None = None
) -> bool:
    """Overwrite config data. Also refreshes the owner's Discord email when
    provided, keeping it current if it changed since the config was created.
    Returns True if a row was updated."""
    values = {"data": data}
    if owner_discord_email is not None:
        values["owner_discord_email"] = owner_discord_email
    async with get_session() as session:
        result = await session.execute(
            update(Config)
            .where(Config.id == config_id)
            .values(**values)
            .returning(Config.id)
        )
        await session.commit()
        return result.scalar_one_or_none() is not None


async def config_delete(config_id: UUID) -> bool:
    """Delete a config row. Returns True if a row was deleted."""
    async with get_session() as session:
        result = await session.execute(
            delete(Config).where(Config.id == config_id).returning(Config.id)
        )
        await session.commit()
        return result.scalar_one_or_none() is not None


async def config_claim(
    config_id: UUID, owner_discord_user_id: str, owner_discord_email: str | None = None
) -> bool:
    """Set the owner if the row is currently unowned. Returns True if this
    call claimed it (False if it was already owned, by anyone, by then)."""
    async with get_session() as session:
        result = await session.execute(
            update(Config)
            .where(Config.id == config_id, Config.owner_discord_user_id.is_(None))
            .values(
                owner_discord_user_id=owner_discord_user_id,
                owner_discord_email=owner_discord_email,
            )
            .returning(Config.id)
        )
        await session.commit()
        return result.scalar_one_or_none() is not None


async def configs_list_with_owner_email() -> list[dict]:
    """Return configs that have a known owner email, for the price-alert
    background job (which filters for target_price itself)."""
    async with get_session() as session:
        result = await session.execute(
            select(
                Config.id,
                Config.data,
                Config.owner_discord_email,
                Config.alert_state,
            ).where(Config.owner_discord_email.is_not(None))
        )
        return [
            {
                "id": row.id,
                "data": row.data,
                "owner_discord_email": row.owner_discord_email,
                "alert_state": row.alert_state,
            }
            for row in result
        ]


async def config_set_alert_state(config_id: UUID, alert_state: dict) -> None:
    """Overwrite the price-alert state blob for a config."""
    async with get_session() as session:
        await session.execute(
            update(Config).where(Config.id == config_id).values(alert_state=alert_state)
        )
        await session.commit()


async def configs_list_for_owner(owner_discord_user_id: str) -> list[dict]:
    """Return configs owned by the given Discord user, newest first."""
    async with get_session() as session:
        result = await session.execute(
            select(Config.id, Config.data, Config.updated_at)
            .where(Config.owner_discord_user_id == owner_discord_user_id)
            .order_by(Config.updated_at.desc())
        )
        return [
            {
                "id": row.id,
                "name": row.data.get("name"),
                "product_count": len(row.data.get("products", [])),
                "updated_at": row.updated_at,
            }
            for row in result
        ]
