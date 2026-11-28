"""
policy.py — Deterministic risk scoring and policy enforcement.

The scoring formula is:
    score = round(100 × (1 − Π(1 − w[category] × severity/5 × confidence)))

where the product runs over all LLM-extracted signals.

Same input always produces the same score (no randomness).
Weights come from the policy row in the database (or config defaults at startup).

Also enforces the approval-gate policy:
  * production_lock is ALWAYS true; this module raises PolicyViolationError
    if any caller tries to disable it.
  * requires_flag = score >= min_score (default 60).
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from models import PolicyModel, RiskTier

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Errors
# ─────────────────────────────────────────────────────────────────────────────

class PolicyViolationError(Exception):
    """Raised when a request violates an immutable policy rule."""


# ─────────────────────────────────────────────────────────────────────────────
# Signal input (mirrors LLM contract in §6)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Signal:
    """A single LLM-extracted risk signal."""

    file: str
    line_start: int
    line_end: int
    category: str         # one of VALID_CATEGORIES
    severity: int         # 1–5
    confidence: float     # 0.0–1.0
    evidence: str         # one-line human-readable justification


VALID_CATEGORIES = frozenset({
    "auth", "payment_pricing", "db_migration", "db_query",
    "api_contract", "critical_ui", "config_secrets", "other",
})

# ─────────────────────────────────────────────────────────────────────────────
# Score computation
# ─────────────────────────────────────────────────────────────────────────────

def compute_score(
    signals: list[Signal],
    weights: dict[str, float],
) -> int:
    """
    Compute the deployment risk score from a list of LLM signals.

    Formula:
        score = round(100 × (1 − Π(1 − w[cat] × sev/5 × conf)))

    The probabilistic combination means:
      * A single HIGH-severity auth signal can push the score past 70 alone.
      * Many LOW-severity signals accumulate but are bounded.
      * Order of signals does not matter (product is commutative).

    Args:
        signals: LLM-extracted signals. May be empty (score → 0).
        weights: Category weight map, e.g. {"auth": 0.9, "other": 0.2}.

    Returns:
        Integer score in [0, 100].
    """
    if not signals:
        return 0

    product = 1.0
    for sig in signals:
        # Clamp inputs to valid ranges
        severity = max(1, min(5, sig.severity))
        confidence = max(0.0, min(1.0, sig.confidence))
        w = weights.get(sig.category, weights.get("other", 0.2))
        term = w * (severity / 5.0) * confidence
        # Clamp term to [0, 1] so the product stays positive
        term = max(0.0, min(1.0, term))
        product *= (1.0 - term)

    raw = 100.0 * (1.0 - product)
    return round(raw)


def get_tier(score: int, low: int = 40, high: int = 70) -> RiskTier:
    """
    Map a score to a RiskTier.

    Args:
        score: 0–100 risk score.
        low:   Upper bound (exclusive) for LOW tier.
        high:  Lower bound (inclusive) for HIGH tier.

    Returns:
        RiskTier.LOW  if score < low
        RiskTier.HIGH if score >= high
        RiskTier.MEDIUM otherwise
    """
    if score < low:
        return RiskTier.LOW
    if score >= high:
        return RiskTier.HIGH
    return RiskTier.MEDIUM


def requires_flag(score: int, min_score: int = 60) -> bool:
    """Return True when score meets or exceeds the approval-gate threshold."""
    return score >= min_score


# ─────────────────────────────────────────────────────────────────────────────
# Policy record helpers
# ─────────────────────────────────────────────────────────────────────────────

def enforce_production_lock(update: dict) -> None:
    """
    Raise PolicyViolationError if the update dict tries to disable production_lock.

    Called by PUT /api/policy before persisting any changes.
    This is a server-side enforcement that cannot be bypassed.
    """
    new_lock = update.get("production_lock")
    if new_lock is False:
        raise PolicyViolationError(
            "production_lock cannot be disabled. "
            "This is a server-side safety constraint enforced by FlagGuard. "
            "Every Flagsmith write requires human approval at the approval gate."
        )


def validate_policy_update(update: dict, current: PolicyModel) -> dict:
    """
    Validate and sanitise a policy update dict.

    Rules:
      * production_lock cannot be disabled (enforced above).
      * low_threshold must be < high_threshold.
      * min_score must be in [0, 100].
      * category_weights values must be in [0.0, 1.0].

    Returns the sanitised dict ready to apply to PolicyModel.
    Raises PolicyViolationError or ValueError on bad input.
    """
    enforce_production_lock(update)

    result: dict = {}

    if "min_score" in update:
        v = int(update["min_score"])
        if not (0 <= v <= 100):
            raise ValueError(f"min_score must be 0–100, got {v}.")
        result["min_score"] = v

    if "low_threshold" in update or "high_threshold" in update:
        low = int(update.get("low_threshold", current.low_threshold))
        high = int(update.get("high_threshold", current.high_threshold))
        if low >= high:
            raise ValueError(
                f"low_threshold ({low}) must be < high_threshold ({high})."
            )
        result["low_threshold"] = low
        result["high_threshold"] = high

    if "category_weights" in update:
        raw = update["category_weights"]
        if not isinstance(raw, dict):
            raise ValueError("category_weights must be a JSON object.")
        sanitised: dict[str, float] = {}
        for cat, w in raw.items():
            if not isinstance(w, (int, float)):
                raise ValueError(f"Weight for '{cat}' must be a number.")
            fw = float(w)
            if not (0.0 <= fw <= 1.0):
                raise ValueError(f"Weight for '{cat}' must be in [0.0, 1.0], got {fw}.")
            sanitised[cat] = fw
        result["category_weights"] = json.dumps(sanitised)

    return result


# ─────────────────────────────────────────────────────────────────────────────
# Conflict check helpers
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ConflictCheckResult:
    """Result of comparing a proposed flag name against existing Flagsmith features."""

    proposed_name: str
    has_collision: bool
    colliding_feature_id: int | None = None
    suggested_name: str | None = None      # e.g. "my_flag_v2"
    reuse_existing: bool = False           # True → show "reuse existing flag" option


def check_flag_name_conflict(
    proposed_name: str,
    existing_names: list[str],          # case-insensitive comparison
    existing_ids: dict[str, int],       # name (lower) → feature id
) -> ConflictCheckResult:
    """
    Case-insensitive collision check against existing Flagsmith features.

    If a collision is found, generates a suffixed alternative name:
        my_flag → my_flag_v2 → my_flag_v3 (up to _v9).
    If even the suffixed name collides, falls back to suggesting reuse of the
    existing flag.

    Args:
        proposed_name:  Flag name from the LLM remediation.
        existing_names: Lower-cased names of all existing features.
        existing_ids:   Map of lower-cased name → Flagsmith feature id.

    Returns:
        ConflictCheckResult.
    """
    name_lower = proposed_name.lower()
    lower_set = {n.lower() for n in existing_names}

    if name_lower not in lower_set:
        return ConflictCheckResult(
            proposed_name=proposed_name,
            has_collision=False,
        )

    # Collision — try suffixed names
    for version in range(2, 10):
        candidate = f"{proposed_name}_v{version}"
        if candidate.lower() not in lower_set:
            return ConflictCheckResult(
                proposed_name=proposed_name,
                has_collision=True,
                colliding_feature_id=existing_ids.get(name_lower),
                suggested_name=candidate,
                reuse_existing=False,
            )

    # All suffixes taken — suggest reuse
    return ConflictCheckResult(
        proposed_name=proposed_name,
        has_collision=True,
        colliding_feature_id=existing_ids.get(name_lower),
        suggested_name=None,
        reuse_existing=True,
    )

