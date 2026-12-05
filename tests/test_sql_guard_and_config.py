"""Unit tests for SQL guardrails, environment config, and MultiEnvMetaDb routing."""

from __future__ import annotations

import pytest

from ahd_mcp.config import Settings, normalize_env
from ahd_mcp.db import MultiEnvMetaDb
from ahd_mcp.sql_guard import SqlGuard, SqlValidationError


def test_sql_guard_allows_meta_schema_joins_and_ctes() -> None:
    guard = SqlGuard(allowed_schema="meta_schema", default_limit=100, max_limit=500)
    sql = """
    WITH latest_sessions AS (
        SELECT ods_load_session_id, ods_settings_uuid, session_failed, session_start
        FROM meta_schema.ods_load_session
        WHERE session_failed IS TRUE
    )
    SELECT
        s.ods_load_session_id,
        cfg.ods_table_schema,
        cfg.ods_table_name,
        l.code,
        l.message
    FROM latest_sessions AS s
    JOIN ods_load_settings AS cfg ON cfg.ods_settings_uuid = s.ods_settings_uuid
    LEFT JOIN ods_load_session_logs AS l ON l.ods_load_session_id = s.ods_load_session_id
    ORDER BY s.session_start DESC
    """
    validated = guard.validate(sql, requested_limit=25)
    assert not validated.is_explain
    assert validated.applied_limit == 25
    assert validated.sql.endswith("LIMIT 25")


def test_sql_guard_clamps_limit_and_allows_plain_explain() -> None:
    guard = SqlGuard(allowed_schema="meta_schema", default_limit=100, max_limit=500)

    capped = guard.validate("SELECT * FROM watermarks", requested_limit=2000)
    assert capped.applied_limit == 500
    assert capped.sql.endswith("LIMIT 500")

    explained = guard.validate("EXPLAIN SELECT * FROM ods_load_session")
    assert explained.is_explain


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "INSERT INTO meta_schema.watermarks VALUES ('a', 'ods')",
        "UPDATE ods_load_settings SET enabled_flag = false",
        "DELETE FROM ods_load_session",
        "DROP TABLE ods_load_session",
        "SELECT * FROM ods_load_session; SELECT * FROM watermarks",
        "SELECT * INTO temp_copy FROM ods_load_session",
        "SELECT * FROM public.users",
        "SELECT pg_sleep(10)",
        "EXPLAIN ANALYZE SELECT * FROM ods_load_session",
    ],
)
def test_sql_guard_blocks_unsafe_queries(bad_sql: str) -> None:
    guard = SqlGuard(allowed_schema="meta_schema", default_limit=100, max_limit=500)
    with pytest.raises(SqlValidationError):
        guard.validate(bad_sql)


def test_normalize_env_and_settings() -> None:
    assert normalize_env("dev") == "DEV"
    assert normalize_env(" Test ") == "TEST"
    assert normalize_env("PROD") == "PROD"

    with pytest.raises(ValueError, match="Unsupported environment"):
        normalize_env("stage")

    cfg = Settings(
        pg_dsn_dev="postgresql://ro@dev:5432/db",
        pg_dsn_test="  ",
        pg_dsn_prod="postgresql://ro@prod:5432/db",
        default_env="dev",
    )
    assert cfg.default_env == "DEV"
    assert cfg.dsn_for("DEV") == "postgresql://ro@dev:5432/db"
    assert cfg.dsn_for("TEST") is None
    assert cfg.configured_envs() == ["DEV", "PROD"]


def test_multi_env_db_switching_and_override() -> None:
    cfg = Settings(
        pg_dsn_dev="postgresql://ro@dev:5432/db",
        pg_dsn_test="postgresql://ro@test:5432/db",
        pg_dsn_prod=None,
        default_env="DEV",
    )
    db = MultiEnvMetaDb(cfg, SqlGuard(allowed_schema="meta_schema"))

    initial = db.list_environments()
    assert initial["active_env"] == "DEV"
    assert [e["configured"] for e in initial["environments"]] == [True, True, False]

    # Explicit override does not mutate active_env
    assert db.resolve_env("test") == "TEST"
    assert db.active_env == "DEV"

    # Switching updates active_env
    switched = db.set_environment("test")
    assert switched == {"previous_env": "DEV", "active_env": "TEST", "schema": "meta_schema"}
    assert db.active_env == "TEST"

    # Selecting unconfigured environment fails clearly
    with pytest.raises(ValueError, match="AHD_PG_DSN_PROD"):
        db.set_environment("PROD")
