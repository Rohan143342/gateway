"""PostgreSQL async connection pool and SQL migration runner."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


async def create_db_pool(database_url: str) -> AsyncConnectionPool:
    """Create and open an async PostgreSQL connection pool returning dict rows."""
    pool = AsyncConnectionPool(
        conninfo=database_url,
        min_size=2,
        max_size=20,
        open=False,
        kwargs={"row_factory": dict_row, "autocommit": False},
    )
    await pool.open(wait=True)
    return pool


async def run_migrations(pool: AsyncConnectionPool, migrations_dir: Optional[Path] = None) -> None:
    """Apply ordered SQL migrations idempotently with a schema_migrations tracking table."""
    if migrations_dir is None:
        for parent in Path(__file__).resolve().parents:
            candidate = parent / "migrations"
            if candidate.is_dir():
                migrations_dir = candidate
                break
        else:
            raise FileNotFoundError("Could not locate the migrations directory")

    sql_files = sorted(migrations_dir.glob("*.sql"))
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT pg_advisory_xact_lock(1868849001, 1)")
            await cur.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    filename TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
                )
                """
            )
            await cur.execute("SELECT filename FROM schema_migrations")
            applied = {row["filename"] for row in await cur.fetchall()}

            for path in sql_files:
                if path.name in applied:
                    continue
                sql = path.read_text(encoding="utf-8")
                await cur.execute(sql)
                await cur.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s) ON CONFLICT DO NOTHING",
                    (path.name,),
                )
        await conn.commit()
