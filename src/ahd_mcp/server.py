"""MCP server entrypoint for schema-driven ODS load analysis across DEV/TEST/PROD."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from ahd_mcp.config import Settings
from ahd_mcp.db import MultiEnvMetaDb
from ahd_mcp.sql_guard import SqlGuard

_READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)

_STATE_SWITCH = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def _read_schema_docs(cfg: Settings) -> str:
    if cfg.schema_docs_path.exists():
        return cfg.schema_docs_path.read_text(encoding="utf-8")
    return (
        f"# {cfg.meta_schema} Documentation\n\n"
        f"Documentation file not found at `{cfg.schema_docs_path}`. "
        "Use `describe_meta_schema` to inspect tables directly."
    )


def create_server(settings: Settings | None = None) -> FastMCP:
    """Create and configure the schema-driven multi-environment ODS MCP server."""
    cfg = settings or Settings()
    sql_guard = SqlGuard(
        allowed_schema=cfg.meta_schema,
        default_limit=cfg.default_limit,
        max_limit=cfg.max_limit,
    )
    db = MultiEnvMetaDb(cfg, sql_guard=sql_guard)

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await db.aclose()

    mcp = FastMCP(
        name="ahd-ods-loads",
        instructions=(
            "Read-only MCP server for analyzing ODS load settings, sessions, stage logs, and "
            f"watermarks (DAG ods_main) in PostgreSQL schema '{cfg.meta_schema}' across three "
            "isolated environments: DEV, TEST, and PROD.\n"
            "Rules:\n"
            "1. Before writing your first SQL query, call `get_meta_schema_docs` (or read "
            "resource `ahd://ods/meta-schema-docs`) to learn exact table names, columns, join keys "
            "(`ods_settings_uuid`/`settings_uuid`, `ods_load_session_id`/`last_load_session`), "
            "`session_failed` semantics, and Watermarks behavior.\n"
            "2. Check `list_environments` or switch with `set_environment` (DEV | TEST | PROD), "
            "or pass `env` explicitly to `query_meta_schema` / `describe_meta_schema`.\n"
            "3. Generate clean read-only PostgreSQL SELECT queries and always state in your final "
            "answer which environment (`DEV`, `TEST`, or `PROD`) the data came from."
        ),
        host=cfg.host,
        port=cfg.port,
        lifespan=lifespan,
    )

    @mcp.tool(annotations=_READ_ONLY)
    async def list_environments() -> dict[str, Any]:
        """List DEV/TEST/PROD environments, whether each DSN is configured, and which is active."""
        return db.list_environments()

    @mcp.tool(annotations=_STATE_SWITCH)
    async def set_environment(env: str) -> dict[str, Any]:
        """Switch the default active environment (`DEV`, `TEST`, or `PROD`) for subsequent queries."""
        return db.set_environment(env)

    @mcp.tool(annotations=_READ_ONLY)
    async def get_meta_schema_docs() -> str:
        """Return full Markdown documentation of the 5 `meta_schema` tables and Watermarks."""
        return _read_schema_docs(cfg)

    @mcp.tool(annotations=_READ_ONLY)
    async def describe_meta_schema(env: str | None = None) -> dict[str, Any]:
        """Introspect live tables, columns, and comments in `meta_schema` for the target env."""
        return await db.describe_schema(env=env)

    @mcp.tool(annotations=_READ_ONLY)
    async def query_meta_schema(
        sql: str,
        env: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Execute a generated read-only SELECT/WITH/EXPLAIN SQL query against `meta_schema`.

        Optionally pass `env` (`DEV` | `TEST` | `PROD`) to override the currently active env.
        """
        return await db.query_readonly(sql=sql, env=env, limit=limit)

    @mcp.resource("ahd://ods/meta-schema-docs", mime_type="text/markdown")
    def get_meta_schema_resource() -> str:
        """Markdown documentation of `meta_schema` tables and Watermarks for DAG `ods_main`."""
        return _read_schema_docs(cfg)

    @mcp.prompt()
    def analyze_ods_loads(question: str, env: str = "") -> str:
        """Guide the agent to inspect schema docs, choose environment, and run generated SQL."""
        env_line = (
            f"Используй среду `{env.strip().upper()}` (передай её параметром `env` или выбери через `set_environment`)."
            if env.strip()
            else "Проверь активную среду через `list_environments` (при необходимости уточни или переключи через `set_environment`)."
        )
        return (
            f"Задача по анализу загрузок ODS (DAG ods_main): {question}\n"
            f"1. {env_line}\n"
            "2. Прочитай документацию таблиц через `get_meta_schema_docs` (если ещё не читал в этом диалоге).\n"
            "3. Сгенерируй точный read-only `SELECT`-запрос (используй `JOIN` по `ods_settings_uuid` / "
            "`ods_load_session_id` / `settings_uuid`) и выполни его через `query_meta_schema`.\n"
            "4. В ответе обязательно укажи, в какой среде (`DEV` / `TEST` / `PROD`) выполнен запрос, и приведи ключевые факты."
        )

    return mcp


def main() -> None:
    """Run the MCP server with the configured transport."""
    cfg = Settings()
    mcp = create_server(cfg)
    mcp.run(transport=cfg.transport)


if __name__ == "__main__":
    main()
