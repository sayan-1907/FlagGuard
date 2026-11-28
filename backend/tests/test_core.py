"""
Unit tests for deterministic core modules:
  * models.ProposalStatus state machine
  * heuristics.triage + extract_right_side_lines
  * policy.compute_score + tiers + production lock + conflict check
  * validate.validate_remediation
"""

from __future__ import annotations

import pytest

import heuristics
import policy
import validate as val
from github_client import PRFile, parse_pr_url, should_skip_file, GitHubURLError
from models import InvalidTransitionError, ProposalStatus, RiskTier


# ─────────────────────────────────────────────────────────────────────────────
# State machine
# ─────────────────────────────────────────────────────────────────────────────

def test_state_machine_legal_transitions():
    ProposalStatus.ANALYZING.transition_to(ProposalStatus.PENDING_APPROVAL)
    ProposalStatus.ANALYZING.transition_to(ProposalStatus.SAFE_NO_ACTION)
    ProposalStatus.ANALYZING.transition_to(ProposalStatus.FAILED_ANALYSIS)
    ProposalStatus.PENDING_APPROVAL.transition_to(ProposalStatus.EXECUTING)
    ProposalStatus.PENDING_APPROVAL.transition_to(ProposalStatus.REJECTED)
    ProposalStatus.PENDING_APPROVAL.transition_to(ProposalStatus.STALE)
    ProposalStatus.EXECUTING.transition_to(ProposalStatus.EXECUTED)
    ProposalStatus.EXECUTING.transition_to(ProposalStatus.PARTIAL_FAILURE)
    ProposalStatus.PARTIAL_FAILURE.transition_to(ProposalStatus.EXECUTED)
    ProposalStatus.PARTIAL_FAILURE.transition_to(ProposalStatus.ROLLED_BACK)
    ProposalStatus.EXECUTED.transition_to(ProposalStatus.ROLLED_BACK)


@pytest.mark.parametrize(
    "src,dst",
    [
        (ProposalStatus.ANALYZING, ProposalStatus.EXECUTED),
        (ProposalStatus.SAFE_NO_ACTION, ProposalStatus.EXECUTING),
        (ProposalStatus.REJECTED, ProposalStatus.EXECUTING),
        (ProposalStatus.ROLLED_BACK, ProposalStatus.EXECUTED),
        (ProposalStatus.PENDING_APPROVAL, ProposalStatus.ROLLED_BACK),
        (ProposalStatus.FAILED_ANALYSIS, ProposalStatus.PENDING_APPROVAL),
    ],
)
def test_state_machine_illegal_transitions(src: ProposalStatus, dst: ProposalStatus):
    with pytest.raises(InvalidTransitionError):
        src.transition_to(dst)


# ─────────────────────────────────────────────────────────────────────────────
# GitHub URL + file skip heuristics
# ─────────────────────────────────────────────────────────────────────────────

def test_parse_pr_url():
    assert parse_pr_url("https://github.com/acme/shop/pull/42") == ("acme", "shop", 42)
    assert parse_pr_url("https://github.com/acme/shop/pull/7/files") == ("acme", "shop", 7)
    with pytest.raises(GitHubURLError):
        parse_pr_url("https://gitlab.com/acme/shop/pull/1")
    with pytest.raises(GitHubURLError):
        parse_pr_url("https://github.com/acme/shop/issues/1")


def test_should_skip_file():
    assert should_skip_file("package-lock.json") is True
    assert should_skip_file("frontend/pnpm-lock.yaml") is True
    assert should_skip_file("backend/tests/test_pricing.py") is True
    assert should_skip_file("assets/logo.png") is True
    assert should_skip_file("src/pricing.py") is False
    assert should_skip_file("src/components/Checkout.tsx") is False


# ─────────────────────────────────────────────────────────────────────────────
# Heuristics + RIGHT-side diff parsing
# ─────────────────────────────────────────────────────────────────────────────

def test_heuristics_triage_and_right_side_lines():
    patch = (
        "@@ -1,4 +1,6 @@\n"
        " def header():\n"
        "     pass\n"
        "-old_price = 10\n"
        "+def apply_discount(total, tier):\n"
        "+    if tier == 'vip':\n"
        "+        return total * 0.75\n"
        "+    return total * 0.9\n"
    )
    files = [
        PRFile(
            filename="src/pricing.py",
            status="modified",
            additions=4,
            deletions=1,
            changes=5,
            patch=patch,
            blob_url="",
            sha="abc",
        )
    ]
    res = heuristics.triage(files)
    assert res.has_candidates is True
    assert "payment_pricing" in res.candidates[0].matched_categories

    right_lines = heuristics.extract_right_side_lines(patch)
    # New side lines are 1, 2, 3, 4, 5, 6 ('-' line does not increment right side)
    assert right_lines == {1, 2, 3, 4, 5, 6}


# ─────────────────────────────────────────────────────────────────────────────
# Policy + Deterministic Scoring
# ─────────────────────────────────────────────────────────────────────────────

def test_scoring_determinism_and_formula():
    weights = {
        "auth": 0.9,
        "payment_pricing": 0.9,
        "db_migration": 0.9,
        "api_contract": 0.7,
        "critical_ui": 0.6,
        "config_secrets": 0.6,
        "db_query": 0.5,
        "other": 0.2,
    }
    signals = [
        policy.Signal("src/pricing.py", 4, 6, "payment_pricing", 5, 0.95, "Discount change")
    ]
    # 100 * (1 - (1 - 0.9 * (5/5) * 0.95)) = 85.5 -> round -> 86
    s1 = policy.compute_score(signals, weights)
    s2 = policy.compute_score(signals, weights)
    assert s1 == s2 == 86
    assert policy.get_tier(s1) == RiskTier.HIGH
    assert policy.requires_flag(s1, min_score=60) is True
    assert policy.compute_score([], weights) == 0
    assert policy.get_tier(39) == RiskTier.LOW
    assert policy.get_tier(40) == RiskTier.MEDIUM
    assert policy.get_tier(69) == RiskTier.MEDIUM
    assert policy.get_tier(70) == RiskTier.HIGH


def test_production_lock_cannot_be_disabled():
    with pytest.raises(policy.PolicyViolationError):
        policy.enforce_production_lock({"production_lock": False})


def test_conflict_check_case_insensitive():
    res = policy.check_flag_name_conflict(
        "Dynamic_Discount",
        ["dynamic_discount", "dynamic_discount_v2"],
        {"dynamic_discount": 11, "dynamic_discount_v2": 12},
    )
    assert res.has_collision is True
    assert res.colliding_feature_id == 11
    assert res.suggested_name == "Dynamic_Discount_v3"


# ─────────────────────────────────────────────────────────────────────────────
# Validation
# ─────────────────────────────────────────────────────────────────────────────

def test_validation_checks():
    assert val.validate_flag_name("valid_flag_1") == []
    assert val.validate_flag_name("InvalidFlag") != []
    assert val.validate_flag_name("ab") != []

    file_content = (
        "from flagsmith import Flagsmith\n\n"
        "def apply_discount(total: float, tier: str) -> float:\n"
        "    if tier == 'vip':\n"
        "        return total * 0.75\n"
        "    return total * 0.9\n"
    )
    orig = (
        "def apply_discount(total: float, tier: str) -> float:\n"
        "    if tier == 'vip':\n"
        "        return total * 0.75"
    )
    wrapped = (
        "def apply_discount(total: float, tier: str) -> float:\n"
        "    if _flagsmith.get_environment_flags().is_feature_enabled('vip_discount'):\n"
        "        if tier == 'vip':\n"
        "            return total * 0.75\n"
        "    return total * 0.9"
    )
    res = val.validate_remediation(
        flag_name="vip_discount",
        original_code=orig,
        wrapped_code=wrapped,
        language="python",
        target_file="src/pricing.py",
        file_content=file_content,
        existing_flag_names=["other_flag"],
    )
    assert res.valid is True
    assert res.errors == []

