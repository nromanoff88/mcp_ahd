"""MCP server entrypoint for schema-driven ODS load analysis across DEV/TEST/PROD."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from ahd_mcp.config import Settings
from ahd_mcp.db import MultiEnvMetaDb
from ahd_mcp.sql_guard import SqlGuard

_READ_ONLY = ToolAnnotations.model_validate(
    {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)

_STATE_SWITCH = ToolAnnotations.model_validate(
    {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)


def _read_schema_docs(cfg: Settings) -> str:
    if cfg.schema_docs_path.exists():
        return cfg.schema_docs_path.read_text(encoding="utf-8")
    return (
        f"# {cfg.meta_schema} Documentation\n\n"
        f"Documentation file not found at `{cfg.schema_docs_path}`. "
        "Use `describe_meta_schema` to inspect tables directly."
    )


def _build_transport_security(cfg: Settings) -> TransportSecuritySettings | None:
    """Configure DNS rebinding protection for remote/Docker HTTP bindings."""
    if cfg.allowed_hosts:
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *cfg.allowed_hosts],
        )
    if cfg.host == "0.0.0.0":
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return None


def create_server(settings: Settings | None = None) -> MCPServer:
    """Create and configure the schema-driven multi-environment ODS MCP server."""
    cfg = settings or Settings()
    sql_guard = SqlGuard(
        allowed_schema=cfg.meta_schema,
        default_limit=cfg.default_limit,
        max_limit=cfg.max_limit,
    )
    db = MultiEnvMetaDb(cfg, sql_guard=sql_guard)

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await db.aclose()

    server_kwargs: dict[str, Any] = {
        "name": "ahd-ods-loads",
        "instructions": (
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
        "lifespan": lifespan,
    }
    transport_security = _build_transport_security(cfg)
    if (
        transport_security is not None
        and "transport_security" in inspect.signature(MCPServer.__init__).parameters
    ):
        server_kwargs["transport_security"] = transport_security

    mcp = MCPServer(**server_kwargs)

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
    if cfg.transport == "stdio":
        mcp.run(transport="stdio")
        return

    run_params = inspect.signature(mcp.run).parameters
    if "host" in run_params and "port" in run_params:
        mcp.run(transport="streamable-http", host=cfg.host, port=cfg.port)
        return

    import uvicorn

    transport_security = _build_transport_security(cfg)
    app_params = inspect.signature(mcp.streamable_http_app).parameters
    if transport_security is not None and "transport_security" in app_params:
        app = mcp.streamable_http_app(transport_security=transport_security)
    else:
        app = mcp.streamable_http_app()
    uvicorn.run(app, host=cfg.host, port=cfg.port)


if __name__ == "__main__":
    main()
