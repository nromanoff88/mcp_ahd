"""AST-based read-only SQL guardrail scoped to a single PostgreSQL schema."""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError


class SqlValidationError(ValueError):
    """Raised when an SQL query violates read-only or schema guardrails."""


@dataclass(frozen=True, slots=True)
class ValidatedSql:
    """Validated and bounded read-only SQL statement."""

    sql: str
    applied_limit: int
    is_explain: bool


_ALLOWED_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery)

_FORBIDDEN_FUNCTIONS = frozenset(
    {
        "pg_sleep",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "lo_import",
        "lo_export",
        "lo_unlink",
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "query_to_xml",
        "copy_from",
        "copy_to",
    }
)


class SqlGuard:
    """Validates PostgreSQL SQL via sqlglot AST and enforces single-schema + LIMIT caps."""

    def __init__(
        self,
        allowed_schema: str = "meta_schema",
        default_limit: int = 100,
        max_limit: int = 500,
    ) -> None:
        self._allowed_schema = allowed_schema.strip().lower()
        self._default_limit = default_limit
        self._max_limit = max_limit

    def validate(self, raw_sql: str, requested_limit: int | None = None) -> ValidatedSql:
        """Ensure `raw_sql` is a single safe read-only query against `allowed_schema`."""
        stripped = raw_sql.strip()
        if not stripped:
            raise SqlValidationError("SQL query must not be empty.")

        try:
            statements = [s for s in sqlglot.parse(stripped, read="postgres") if s is not None]
        except ParseError as exc:
            raise SqlValidationError(f"Failed to parse PostgreSQL SQL: {exc}") from exc

        if len(statements) != 1:
            raise SqlValidationError("Exactly one SQL statement is allowed per call.")

        root = statements[0]
        is_explain = False
        query_node: exp.Expression = root

        if isinstance(root, exp.Explain):
            if root.args.get("analyze"):
                raise SqlValidationError("EXPLAIN ANALYZE is forbidden; use plain EXPLAIN.")
            if root.this is None:
                raise SqlValidationError("EXPLAIN statement is missing an inner query.")
            is_explain = True
            query_node = root.this

        if not isinstance(query_node, _ALLOWED_ROOTS):
            raise SqlValidationError(
                f"Only SELECT / WITH / set-operations / EXPLAIN are allowed (got {type(query_node).__name__})."
            )

        self._check_forbidden(query_node)
        self._check_schemas(query_node)

        limit = self._resolve_limit(requested_limit)
        rendered = root.sql(dialect="postgres").rstrip(";").strip()
        if not is_explain:
            rendered = f"SELECT * FROM ({rendered}) AS _ro LIMIT {limit}"

        return ValidatedSql(sql=rendered, applied_limit=limit, is_explain=is_explain)

    def _resolve_limit(self, requested_limit: int | None) -> int:
        if requested_limit is None:
            return self._default_limit
        if requested_limit < 1:
            raise SqlValidationError("limit must be >= 1.")
        return min(requested_limit, self._max_limit)

    def _check_forbidden(self, node: exp.Expression) -> None:
        for into_node in node.find_all(exp.Into):
            raise SqlValidationError(f"SELECT INTO is forbidden ({into_node.sql(dialect='postgres')}).")

        for func_node in node.find_all(exp.Func):
            name = func_node.sql_name().lower()
            if name in _FORBIDDEN_FUNCTIONS:
                raise SqlValidationError(f"Function '{name}' is forbidden.")

        for anon_node in node.find_all(exp.Anonymous):
            name = anon_node.name.lower()
            if name in _FORBIDDEN_FUNCTIONS:
                raise SqlValidationError(f"Function '{name}' is forbidden.")

    def _check_schemas(self, node: exp.Expression) -> None:
        cte_names = {
            cte.alias_or_name.lower()
            for cte in node.find_all(exp.CTE)
            if cte.alias_or_name
        }

        for table in node.find_all(exp.Table):
            if table.catalog:
                raise SqlValidationError(f"Cross-database reference '{table.catalog}' is forbidden.")

            schema_name = (table.db or "").strip().lower()
            table_name = (table.name or "").strip().lower()

            if not schema_name and table_name in cte_names:
                continue

            # Unqualified tables resolve via connection search_path=meta_schema.
            if schema_name and schema_name != self._allowed_schema:
                raise SqlValidationError(
                    f"Schema '{schema_name}' is not allowed; only '{self._allowed_schema}' is permitted."
                )
