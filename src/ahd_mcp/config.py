"""Flat application settings with DEV/TEST/PROD PostgreSQL DSNs."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, cast

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["DEV", "TEST", "PROD"]
ENVIRONMENTS: tuple[Environment, ...] = ("DEV", "TEST", "PROD")


def normalize_env(value: str) -> Environment:
    """Normalize an environment name (`dev`/`test`/`prod`) to canonical uppercase."""
    upper = value.strip().upper()
    if upper not in ENVIRONMENTS:
        raise ValueError(
            f"Unsupported environment '{value}'. Expected one of: {', '.join(ENVIRONMENTS)}."
        )
    return cast(Environment, upper)


class Settings(BaseSettings):
    """Configuration for the multi-environment AHD ODS Load Analyzer MCP server."""

    model_config = SettingsConfigDict(
        env_prefix="AHD_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    pg_dsn_dev: str | None = None
    pg_dsn_test: str | None = None
    pg_dsn_prod: str | None = None
    default_env: Environment = "DEV"

    meta_schema: str = "meta_schema"

    statement_timeout_ms: int = 5000
    default_limit: int = 100
    max_limit: int = 500
    max_cell_chars: int = 2000

    schema_docs_path: Path = Path("tables/meta_schema_tables.md")

    transport: Literal["stdio", "streamable-http"] = "stdio"
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_hosts: list[str] = Field(default_factory=list)

    @field_validator("default_env", mode="before")
    @classmethod
    def _validate_default_env(cls, value: object) -> Environment:
        if isinstance(value, str):
            return normalize_env(value)
        raise ValueError(f"Unsupported default_env value: {value!r}")

    def dsn_for(self, env: Environment) -> str | None:
        """Return configured non-empty DSN for `env`, or `None` if not configured."""
        raw = {
            "DEV": self.pg_dsn_dev,
            "TEST": self.pg_dsn_test,
            "PROD": self.pg_dsn_prod,
        }[env]
        if raw is None:
            return None
        cleaned = raw.strip()
        return cleaned or None

    def configured_envs(self) -> list[Environment]:
        """Return environments that have a non-empty DSN configured."""
        return [env for env in ENVIRONMENTS if self.dsn_for(env) is not None]
