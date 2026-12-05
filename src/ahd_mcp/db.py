"""Multi-environment (DEV/TEST/PROD) read-only PostgreSQL access for `meta_schema`."""

from __future__ import annotations

import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg

from ahd_mcp.config import ENVIRONMENTS, Environment, Settings, normalize_env
from ahd_mcp.sql_guard import SqlGuard


class MultiEnvMetaDb:
    """Manages lazy read-only asyncpg pools for DEV, TEST, and PROD PostgreSQL instances."""

    def __init__(self, settings: Settings, sql_guard: SqlGuard) -> None:
        self._settings = settings
        self._sql_guard = sql_guard
        self._pools: dict[Environment, asyncpg.Pool] = {}
        self._active_env: Environment = settings.default_env

    @property
    def active_env(self) -> Environment:
        """Return the currently selected default environment."""
        return self._active_env

    def resolve_env(self, env: str | None = None) -> Environment:
        """Resolve explicit `env` or active default and ensure its DSN is configured."""
        target = normalize_env(env) if env is not None and env.strip() else self._active_env
        if self._settings.dsn_for(target) is None:
            configured = self._settings.configured_envs()
            configured_hint = ", ".join(configured) if configured else "none"
            raise ValueError(
                f"Environment '{target}' is not configured (AHD_PG_DSN_{target} is empty). "
                f"Configured environments: {configured_hint}."
            )
        return target

    def list_environments(self) -> dict[str, Any]:
        """Return configuration and connection status for DEV, TEST, and PROD."""
        return {
            "active_env": self._active_env,
            "schema": self._settings.meta_schema,
            "environments": [
                {
                    "env": env,
                    "configured": self._settings.dsn_for(env) is not None,
                    "connected": env in self._pools,
                    "is_active": env == self._active_env,
                }
                for env in ENVIRONMENTS
            ],
        }

    def set_environment(self, env: str) -> dict[str, Any]:
        """Switch the active environment after verifying its DSN is configured."""
        target = self.resolve_env(env)
        previous = self._active_env
        self._active_env = target
        return {
            "previous_env": previous,
            "active_env": self._active_env,
            "schema": self._settings.meta_schema,
        }

    async def _get_pool(self, env: Environment) -> asyncpg.Pool:
        pool = self._pools.get(env)
        if pool is not None:
            return pool

        dsn = self._settings.dsn_for(env)
        if dsn is None:
            raise ValueError(
                f"Environment '{env}' is not configured (AHD_PG_DSN_{env} is empty)."
            )

        pool = await asyncpg.create_pool(
            dsn=dsn,
            min_size=1,
            max_size=5,
            server_settings={
                "default_transaction_read_only": "on",
                "statement_timeout": str(self._settings.statement_timeout_ms),
                "search_path": self._settings.meta_schema,
            },
        )
        self._pools[env] = pool
        return pool

    async def describe_schema(self, env: str | None = None) -> dict[str, Any]:
        """Introspect all tables, columns, and Postgres comments in `meta_schema`."""
        target_env = self.resolve_env(env)
        pool = await self._get_pool(target_env)
        sql = """
            SELECT
                t.table_name,
                t.table_type,
                obj_description(c.oid, 'pg_class') AS table_comment,
                col.ordinal_position,
                col.column_name,
                col.data_type,
                col.is_nullable,
                col.column_default,
                col_description(c.oid, col.ordinal_position) AS column_comment
            FROM information_schema.tables AS t
            JOIN information_schema.columns AS col
                ON col.table_schema = t.table_schema
               AND col.table_name = t.table_name
            LEFT JOIN pg_catalog.pg_namespace AS n
                ON n.nspname = t.table_schema
            LEFT JOIN pg_catalog.pg_class AS c
                ON c.relnamespace = n.oid
               AND c.relname = t.table_name
            WHERE t.table_schema = $1
            ORDER BY t.table_name, col.ordinal_position
        """
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            rows = await conn.fetch(sql, self._settings.meta_schema)

        tables: dict[str, dict[str, Any]] = {}
        for row in rows:
            tname = str(row["table_name"])
            if tname not in tables:
                tables[tname] = {
                    "table_name": tname,
                    "table_type": row["table_type"],
                    "comment": row["table_comment"],
                    "columns": [],
                }
            tables[tname]["columns"].append(
                {
                    "name": row["column_name"],
                    "data_type": row["data_type"],
                    "nullable": row["is_nullable"] == "YES",
                    "default": row["column_default"],
                    "comment": row["column_comment"],
                }
            )

        return {
            "env": target_env,
            "schema": self._settings.meta_schema,
            "table_count": len(tables),
            "tables": list(tables.values()),
        }

    async def query_readonly(
        self,
        sql: str,
        env: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Validate SQL with `SqlGuard` and run it read-only inside `meta_schema`."""
        target_env = self.resolve_env(env)
        validated = self._sql_guard.validate(sql, requested_limit=limit)
        pool = await self._get_pool(target_env)

        started = time.perf_counter()
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            records = await conn.fetch(validated.sql)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

        columns = list(records[0].keys()) if records else []
        rows = [self._record_to_dict(rec) for rec in records]
        return {
            "env": target_env,
            "schema": self._settings.meta_schema,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": (not validated.is_explain and len(rows) >= validated.applied_limit),
            "execution_ms": elapsed_ms,
            "applied_limit": validated.applied_limit,
        }

    def _record_to_dict(self, record: asyncpg.Record) -> dict[str, Any]:
        max_chars = self._settings.max_cell_chars
        return {key: _serialize_value(record[key], max_chars=max_chars) for key in record.keys()}

    async def aclose(self) -> None:
        """Close all open asyncpg pools across environments."""
        for pool in self._pools.values():
            await pool.close()
        self._pools.clear()


def _serialize_value(value: Any, max_chars: int) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, str):
        if len(value) > max_chars:
            return f"{value[:max_chars]}... [truncated {len(value) - max_chars} chars]"
        return value
    text = str(value)
    if len(text) > max_chars:
        return f"{text[:max_chars]}... [truncated]"
    return text
