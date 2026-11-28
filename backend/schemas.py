"""
schemas.py — Pydantic v2 request / response schemas for the FlagGuard API.

These are separate from the SQLAlchemy ORM models in models.py.
All API endpoints consume and return these schemas.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from models import (
    AuditAction,
    ExecutionStepStatus,
    ProposalStatus,
    RiskTier,
    RolloutMode,
)


# ─────────────────────────────────────────────────────────────────────────────
# Shared sub-schemas
# ─────────────────────────────────────────────────────────────────────────────

class SignalSchema(BaseModel):
    file: str
    line_start: int
    line_end: int
    category: str
    severity: int = Field(ge=1, le=5)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str


class RemediationSchema(BaseModel):
    target_file: str
    start_line: int
    end_line: int
    original_code: str
    wrapped_code: str
    language: str
    framework: str
    flag_name: str
    flag_description: str
    rollout_mode: RolloutMode = RolloutMode.DARK_LAUNCH
    imports_needed: list[str] = Field(default_factory=list)
    # Populated after conflict check
    conflict_has_collision: bool = False
    conflict_suggested_name: str | None = None
    conflict_reuse_existing: bool = False
    # Populated after validation
    validation_warnings: list[str] = Field(default_factory=list)


class RiskReportSchema(BaseModel):
    signals: list[SignalSchema] = Field(default_factory=list)
    reasoning: list[str] = Field(default_factory=list)
    score: int = Field(ge=0, le=100)
    tier: RiskTier
    requires_flag: bool
    truncated_files: list[str] = Field(default_factory=list)
    pr_title: str = ""
    pr_author: str = ""
    pr_url: str = ""
    total_files_examined: int = 0
    skipped_files: int = 0
    # SDK dependency warning
    sdk_missing_warning: str | None = None


class ExecutionStepSchema(BaseModel):
    id: str
    step_name: str
    status: ExecutionStepStatus
    result: Any = None
    error: str | None = None
    attempt: int
    started_at: datetime
    finished_at: datetime | None = None

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_model(cls, m: Any) -> "ExecutionStepSchema":
        result = None
        if m.result:
            try:
                result = json.loads(m.result)
            except Exception:
                result = m.result
        return cls(
            id=m.id,
            step_name=m.step_name,
            status=m.status,
            result=result,
            error=m.error,
            attempt=m.attempt,
            started_at=m.started_at,
            finished_at=m.finished_at,
        )


class TraceEventSchema(BaseModel):
    id: str
    tool_name: str
    payload_summary: str | None = None
    latency_ms: int | None = None
    status: str
    error: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class AuditLogSchema(BaseModel):
    id: str
    proposal_id: str
    action: AuditAction
    pr_url: str
    actor: str
    flagsmith_feature_id: int | None = None
    flagsmith_feature_name: str | None = None
    github_review_id: int | None = None
    github_comment_id: int | None = None
    github_review_url: str | None = None
    github_comment_url: str | None = None
    is_rolled_back: bool
    rolled_back_at: datetime | None = None
    rollback_mode: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ProposalSchema(BaseModel):
    id: str
    pr_url: str
    repo_full_name: str
    pr_number: int
    head_sha: str
    status: ProposalStatus
    risk_score: int | None = None
    risk_tier: RiskTier | None = None
    requires_flag: bool
    report: RiskReportSchema | None = None
    remediation: RemediationSchema | None = None
    error_detail: str | None = None
    payload_hash: str | None = None
    flagsmith_feature_id: int | None = None
    flagsmith_feature_name: str | None = None
    github_review_id: int | None = None
    github_comment_id: int | None = None
    github_review_url: str | None = None
    github_comment_url: str | None = None
    created_at: datetime
    updated_at: datetime
    execution_steps: list[ExecutionStepSchema] = Field(default_factory=list)
    audit_entries: list[AuditLogSchema] = Field(default_factory=list)

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_model(cls, m: Any) -> "ProposalSchema":
        report = None
        if m.report:
            try:
                report = RiskReportSchema(**json.loads(m.report))
            except Exception:
                pass
        remediation = None
        if m.remediation:
            try:
                remediation = RemediationSchema(**json.loads(m.remediation))
            except Exception:
                pass
        return cls(
            id=m.id,
            pr_url=m.pr_url,
            repo_full_name=m.repo_full_name,
            pr_number=m.pr_number,
            head_sha=m.head_sha,
            status=m.status,
            risk_score=m.risk_score,
            risk_tier=m.risk_tier,
            requires_flag=m.requires_flag,
            report=report,
            remediation=remediation,
            error_detail=m.error_detail,
            payload_hash=m.payload_hash,
            flagsmith_feature_id=m.flagsmith_feature_id,
            flagsmith_feature_name=m.flagsmith_feature_name,
            github_review_id=m.github_review_id,
            github_comment_id=m.github_comment_id,
            github_review_url=m.github_review_url,
            github_comment_url=m.github_comment_url,
            created_at=m.created_at,
            updated_at=m.updated_at,
            execution_steps=[ExecutionStepSchema.from_orm_model(s) for s in m.execution_steps],
            audit_entries=[AuditLogSchema.model_validate(a, from_attributes=True)
                           for a in m.audit_entries],
        )


# ─────────────────────────────────────────────────────────────────────────────
# Request bodies
# ─────────────────────────────────────────────────────────────────────────────

class AnalyzePRRequest(BaseModel):
    pr_url: str = Field(..., description="Full GitHub PR URL, e.g. https://github.com/org/repo/pull/42")

    @field_validator("pr_url")
    @classmethod
    def _validate_pr_url(cls, v: str) -> str:
        import re
        pattern = re.compile(
            r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+",
        )
        if not pattern.match(v.strip()):
            raise ValueError(
                "pr_url must be a valid GitHub PR URL: https://github.com/owner/repo/pull/N"
            )
        return v.strip()


class ApproveRequest(BaseModel):
    proposal_hash: str = Field(
        ...,
        description="SHA-256 hash of the proposal payload (from GET /api/proposals/{id}). "
                    "Prevents approving a tampered proposal.",
    )
    flag_name: str | None = Field(
        default=None,
        description="Override the LLM-proposed flag name. Must match ^[a-z][a-z0-9_]{2,63}$.",
    )
    enable_in_dev: bool = Field(default=True, description="Enable the flag in Development env.")
    enable_in_prod: bool = Field(default=False, description="Enable the flag in Production env.")
    confirm_production: bool = Field(
        default=False,
        description="Required to be true when enable_in_prod=true (double-confirmation gate).",
    )
    rollout_mode: RolloutMode | None = Field(
        default=None,
        description="Override rollout mode. dark_launch (default) or kill_switch.",
    )
    action_mode: Literal["full", "flag_only", "review_only"] = Field(
        default="full",
        description=(
            "full: create flag + post review (default). "
            "flag_only: create flag without posting GitHub review. "
            "review_only: post review without creating a Flagsmith flag."
        ),
    )


class RejectRequest(BaseModel):
    reason: str | None = Field(default=None, description="Optional rejection reason (stored in audit log).")


class RollbackRequest(BaseModel):
    mode: Literal["soft", "hard"] = Field(
        ...,
        description=(
            "soft: disable the flag in all environments (reversible). "
            "hard: DELETE the feature from Flagsmith (irreversible — requires confirm_hard=true)."
        ),
    )
    confirm_hard: bool = Field(
        default=False,
        description="Must be true when mode='hard'. Prevents accidental hard deletes.",
    )


class PolicyUpdateRequest(BaseModel):
    production_lock: bool | None = Field(
        default=None,
        description="Server-side safety lock. Attempting to set false is rejected with 403.",
    )
    min_score: int | None = Field(default=None, ge=0, le=100)
    low_threshold: int | None = Field(default=None, ge=0, le=100)
    high_threshold: int | None = Field(default=None, ge=0, le=100)
    category_weights: dict[str, float] | None = Field(default=None)


class PolicySchema(BaseModel):
    id: int
    production_lock: bool
    min_score: int
    low_threshold: int
    high_threshold: int
    category_weights: dict[str, float]
    updated_at: datetime

    @classmethod
    def from_orm_model(cls, m: Any) -> "PolicySchema":
        return cls(
            id=m.id,
            production_lock=m.production_lock,
            min_score=m.min_score,
            low_threshold=m.low_threshold,
            high_threshold=m.high_threshold,
            category_weights=m.weights_dict(),
            updated_at=m.updated_at,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Standard API responses
# ─────────────────────────────────────────────────────────────────────────────

class AnalyzePRResponse(BaseModel):
    proposal_id: str
    status: ProposalStatus
    message: str = ""


class HealthResponse(BaseModel):
    status: str
    version: str
    llm_provider: str
    llm_model: str
    flagsmith_project_id: int
    environments: list[str]
    deep: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    detail: str
    code: str | None = None

