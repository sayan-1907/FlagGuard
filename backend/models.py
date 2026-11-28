"""
models.py — SQLAlchemy 2.0 ORM models + Pydantic schemas + state machine.

The state machine is enforced deterministically:
  * ProposalStatus.transition_to() raises InvalidTransitionError on illegal moves.
  * No LLM or external system can bypass it.
"""

from __future__ import annotations

import enum
import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


# ─────────────────────────────────────────────────────────────────────────────
# State machine
# ─────────────────────────────────────────────────────────────────────────────

class InvalidTransitionError(Exception):
    """Raised when an illegal state transition is attempted."""


_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"SAFE_NO_ACTION", "FAILED_ANALYSIS", "REJECTED", "ROLLED_BACK"}
)

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "ANALYZING": {"SAFE_NO_ACTION", "PENDING_APPROVAL", "FAILED_ANALYSIS"},
    "PENDING_APPROVAL": {"EXECUTING", "REJECTED", "STALE"},
    "EXECUTING": {"EXECUTED", "PARTIAL_FAILURE"},
    "PARTIAL_FAILURE": {"EXECUTED", "ROLLED_BACK"},
    "EXECUTED": {"ROLLED_BACK"},
    # Terminal — no outgoing edges (key absent means no transitions)
}


class ProposalStatus(str, enum.Enum):
    """
    FlagGuard proposal lifecycle states.

    Allowed transitions (read as "FROM → TO"):
      ANALYZING     → SAFE_NO_ACTION | PENDING_APPROVAL | FAILED_ANALYSIS
      PENDING_APPROVAL → EXECUTING | REJECTED | STALE
      EXECUTING     → EXECUTED | PARTIAL_FAILURE
      PARTIAL_FAILURE → EXECUTED (retry) | ROLLED_BACK (compensate)
      EXECUTED      → ROLLED_BACK
    """

    ANALYZING = "ANALYZING"
    SAFE_NO_ACTION = "SAFE_NO_ACTION"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    FAILED_ANALYSIS = "FAILED_ANALYSIS"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    PARTIAL_FAILURE = "PARTIAL_FAILURE"
    ROLLED_BACK = "ROLLED_BACK"
    REJECTED = "REJECTED"
    STALE = "STALE"

    def transition_to(self, target: "ProposalStatus") -> None:
        """
        Validate that moving from *self* to *target* is legal.
        Raises InvalidTransitionError if the transition is illegal.
        """
        allowed = _ALLOWED_TRANSITIONS.get(self.value, set())
        if target.value not in allowed:
            raise InvalidTransitionError(
                f"Cannot transition proposal from {self.value!r} to {target.value!r}. "
                f"Allowed next states: {sorted(allowed) or 'none (terminal)'}."
            )

    @property
    def is_terminal(self) -> bool:
        """Return True if this status has no outgoing transitions."""
        return self.value in _TERMINAL_STATUSES


class RolloutMode(str, enum.Enum):
    """
    Flag rollout strategy.
    dark_launch: Dev ON, Prod OFF  — new code path dormant in production.
    kill_switch:  Prod ON          — flag-off reverts to old behaviour.
    """

    DARK_LAUNCH = "dark_launch"
    KILL_SWITCH = "kill_switch"


class RiskTier(str, enum.Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ExecutionStepStatus(str, enum.Enum):
    PENDING = "PENDING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    ROLLED_BACK = "ROLLED_BACK"


class AuditAction(str, enum.Enum):
    CREATED = "CREATED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"
    PARTIAL_FAILURE = "PARTIAL_FAILURE"
    ROLLBACK_SOFT = "ROLLBACK_SOFT"
    ROLLBACK_HARD = "ROLLBACK_HARD"
    STALE = "STALE"
    RETRY = "RETRY"


# ─────────────────────────────────────────────────────────────────────────────
# SQLAlchemy base + helpers
# ─────────────────────────────────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, default=str)


# ─────────────────────────────────────────────────────────────────────────────
# ORM models
# ─────────────────────────────────────────────────────────────────────────────

class ProposalModel(Base):
    """
    Central record for one FlagGuard analysis run.

    payload_hash: SHA-256 of the serialised proposal fields; used to detect
                  tampering between analysis and approval.
    head_sha:     GitHub commit SHA at analysis time; re-checked on approve
                  to detect stale PRs (409 if mismatch).
    """

    __tablename__ = "proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    pr_url: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    repo_full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    head_sha: Mapped[str] = mapped_column(String(40), nullable=False)

    status: Mapped[ProposalStatus] = mapped_column(
        Enum(ProposalStatus), nullable=False, default=ProposalStatus.ANALYZING
    )
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_tier: Mapped[RiskTier | None] = mapped_column(Enum(RiskTier), nullable=True)
    requires_flag: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # JSON blobs (stored as TEXT in SQLite)
    report: Mapped[str | None] = mapped_column(Text, nullable=True)        # JSON RiskReport
    remediation: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON Remediation
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Integrity
    payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Flagsmith / GitHub execution results
    flagsmith_feature_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flagsmith_feature_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    github_review_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_comment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_review_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_comment_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    # Relationships
    execution_steps: Mapped[list["ExecutionStepModel"]] = relationship(
        back_populates="proposal", cascade="all, delete-orphan", lazy="selectin"
    )
    trace_events: Mapped[list["TraceEventModel"]] = relationship(
        back_populates="proposal", cascade="all, delete-orphan", lazy="selectin"
    )
    audit_entries: Mapped[list["AuditLogModel"]] = relationship(
        back_populates="proposal", cascade="all, delete-orphan", lazy="selectin"
    )

    # ── Helpers ───────────────────────────────────────────────────────────────

    def compute_payload_hash(self) -> str:
        """
        Compute a deterministic SHA-256 over the proposal's immutable fields.
        Used to detect tampering between analysis and approval.
        """
        payload = {
            "id": self.id,
            "pr_url": self.pr_url,
            "head_sha": self.head_sha,
            "risk_score": self.risk_score,
            "remediation": self.remediation,
        }
        raw = json.dumps(payload, sort_keys=True, default=str).encode()
        return hashlib.sha256(raw).hexdigest()

    def set_status(self, target: ProposalStatus) -> None:
        """
        Transition to a new status, enforcing the state machine.
        Raises InvalidTransitionError on illegal transitions.
        Updates updated_at.
        """
        self.status.transition_to(target)
        self.status = target
        self.updated_at = _utcnow()

    def report_dict(self) -> dict[str, Any] | None:
        return json.loads(self.report) if self.report else None

    def remediation_dict(self) -> dict[str, Any] | None:
        return json.loads(self.remediation) if self.remediation else None


class ExecutionStepModel(Base):
    """
    Tracks each step in the saga (Flagsmith create, env patch, GitHub review/comment).
    Steps are idempotent: re-running checks for existing IDs before acting.
    """

    __tablename__ = "execution_steps"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    proposal_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("proposals.id"), nullable=False, index=True
    )
    step_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[ExecutionStepStatus] = mapped_column(
        Enum(ExecutionStepStatus), nullable=False, default=ExecutionStepStatus.PENDING
    )
    result: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    proposal: Mapped["ProposalModel"] = relationship(back_populates="execution_steps")

    def finish(self, *, success: bool, result: Any = None, error: str | None = None) -> None:
        self.status = ExecutionStepStatus.SUCCESS if success else ExecutionStepStatus.FAILED
        self.result = json.dumps(result, default=str) if result is not None else None
        self.error = error
        self.finished_at = _utcnow()


class TraceEventModel(Base):
    """
    Append-only structured trace — one row per pipeline event.
    Streamed via SSE at GET /api/proposals/{id}/events.
    """

    __tablename__ = "trace_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    proposal_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("proposals.id"), nullable=False, index=True
    )
    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="ok", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    proposal: Mapped["ProposalModel"] = relationship(back_populates="trace_events")


class PolicyModel(Base):
    """
    Singleton policy row (id always 1).
    production_lock is ALWAYS true; server rejects any attempt to unset it.
    """

    __tablename__ = "policy"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    production_lock: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    min_score: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    low_threshold: Mapped[int] = mapped_column(Integer, default=40, nullable=False)
    high_threshold: Mapped[int] = mapped_column(Integer, default=70, nullable=False)
    category_weights: Mapped[str] = mapped_column(Text, nullable=False)  # JSON
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    def weights_dict(self) -> dict[str, float]:
        return json.loads(self.category_weights)


class AuditLogModel(Base):
    """
    Immutable audit trail of every side-effecting action.
    Soft rollback: stores previous_states JSON so it can be re-applied.
    """

    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    proposal_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("proposals.id"), nullable=False, index=True
    )
    action: Mapped[AuditAction] = mapped_column(Enum(AuditAction), nullable=False)
    pr_url: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(64), default="system", nullable=False)

    # Flagsmith artefacts
    flagsmith_feature_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flagsmith_feature_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    flagsmith_feature_state_ids: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list
    previous_env_states: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON {env: bool}
    current_env_states: Mapped[str | None] = mapped_column(Text, nullable=True)    # JSON {env: bool}

    # GitHub artefacts
    github_review_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_comment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    github_review_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    github_comment_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Rollback
    is_rolled_back: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rollback_mode: Mapped[str | None] = mapped_column(String(8), nullable=True)  # "soft"|"hard"

    detail: Mapped[str | None] = mapped_column(Text, nullable=True)   # JSON freeform detail
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    proposal: Mapped["ProposalModel"] = relationship(back_populates="audit_entries")

