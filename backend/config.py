"""
config.py — Application configuration via pydantic-settings.

All values come from environment variables (or .env file).
No secrets are logged or exposed in repr output.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class FlagsmithEnvironment(BaseSettings):
    """A single Flagsmith environment parsed from the FLAGSMITH_ENVIRONMENTS string."""

    name: str
    key: str  # public environment API key (path identifier)


class Settings(BaseSettings):
    """
    FlagGuard application settings.

    Loaded from environment variables; also reads .env if present.
    Secret fields use SecretStr so they are never included in logs or repr.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── LLM ──────────────────────────────────────────────────────────────────
    llm_provider: str = Field("gemini", pattern=r"^(gemini|openai)$")
    llm_model: str = Field("gemini-2.5-flash")
    gemini_api_key: SecretStr | None = Field(default=None)
    openai_api_key: SecretStr | None = Field(default=None)

    # ── GitHub ───────────────────────────────────────────────────────────────
    github_token: SecretStr = Field(...)
    # Comma-separated owner/repo allowlist; enforced on every analyze call.
    github_allowed_repos: str = Field(...)

    @property
    def allowed_repos(self) -> list[str]:
        """Return normalised list of allowed 'owner/repo' strings."""
        return [r.strip().lower() for r in self.github_allowed_repos.split(",") if r.strip()]

    # ── Flagsmith ─────────────────────────────────────────────────────────────
    flagsmith_api_key: SecretStr = Field(...)
    flagsmith_api_url: str = Field("https://api.flagsmith.com/api/v1")
    flagsmith_project_id: int = Field(...)
    # Raw string: "Name:key,Name:key"
    flagsmith_environments: str = Field(...)

    @property
    def environments(self) -> list[FlagsmithEnvironment]:
        """Parse FLAGSMITH_ENVIRONMENTS into typed objects."""
        envs: list[FlagsmithEnvironment] = []
        for part in self.flagsmith_environments.split(","):
            part = part.strip()
            if not part:
                continue
            if ":" not in part:
                raise ValueError(
                    f"FLAGSMITH_ENVIRONMENTS entry '{part}' must be 'Name:key' format."
                )
            name, key = part.split(":", 1)
            envs.append(FlagsmithEnvironment(name=name.strip(), key=key.strip()))
        if len(envs) < 2:
            raise ValueError(
                "FLAGSMITH_ENVIRONMENTS must contain at least two environments "
                "(e.g. Development:key,Production:key)."
            )
        return envs

    # ── Backend server ────────────────────────────────────────────────────────
    backend_host: str = Field("127.0.0.1")
    backend_port: int = Field(8000)
    database_url: str = Field("sqlite+aiosqlite:///./flagguard.db")
    flagguard_admin_token: SecretStr | None = Field(default=None)

    # ── Policy / Scoring ─────────────────────────────────────────────────────
    policy_min_score: int = Field(60, ge=0, le=100)
    policy_low_threshold: int = Field(40, ge=0, le=100)
    policy_high_threshold: int = Field(70, ge=0, le=100)

    # Category weights: auth/payment/db_migration 0.9, api_contract 0.7,
    # critical_ui/config_secrets 0.6, db_query 0.5, other 0.2
    category_weights: dict[str, float] = Field(
        default={
            "auth": 0.9,
            "payment_pricing": 0.9,
            "db_migration": 0.9,
            "api_contract": 0.7,
            "critical_ui": 0.6,
            "config_secrets": 0.6,
            "db_query": 0.5,
            "other": 0.2,
        }
    )

    # ── Frontend ──────────────────────────────────────────────────────────────
    vite_port: int = Field(5173)
    vite_api_base_url: str = Field("http://127.0.0.1:8000")

    # ── Validation ────────────────────────────────────────────────────────────
    @model_validator(mode="after")
    def _check_llm_key(self) -> "Settings":
        if self.llm_provider == "gemini" and not self.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required when LLM_PROVIDER=gemini.")
        if self.llm_provider == "openai" and not self.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai.")
        return self

    @field_validator("policy_low_threshold", "policy_high_threshold", mode="after")
    @classmethod
    def _check_thresholds(cls, v: int) -> int:
        return v

    @model_validator(mode="after")
    def _check_threshold_order(self) -> "Settings":
        if self.policy_low_threshold >= self.policy_high_threshold:
            raise ValueError(
                "POLICY_LOW_THRESHOLD must be less than POLICY_HIGH_THRESHOLD."
            )
        return self

    def redacted_dict(self) -> dict[str, Any]:
        """Return a loggable dict with secrets replaced by '[REDACTED]'."""
        d = self.model_dump()
        for field_name, field_info in self.model_fields.items():
            annotation = field_info.annotation
            # Redact SecretStr fields
            if annotation is SecretStr or (
                hasattr(annotation, "__args__")
                and SecretStr in getattr(annotation, "__args__", ())
            ):
                if d.get(field_name) is not None:
                    d[field_name] = "[REDACTED]"
        return d


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached Settings singleton."""
    return Settings()

