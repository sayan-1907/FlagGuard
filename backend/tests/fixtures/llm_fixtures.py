"""
Recorded LLM fixtures for deterministic tests (no live LLM calls needed).
"""

from __future__ import annotations

from llm_client import LLMSignal, RemediationResponse, SignalResponse


def high_risk_pricing_signals() -> SignalResponse:
    return SignalResponse(
        signals=[
            LLMSignal(
                file="src/pricing.py",
                line_start=4,
                line_end=7,
                category="payment_pricing",
                severity=5,
                confidence=0.95,
                evidence="Changes dynamic discount calculation directly in checkout pricing path.",
            )
        ],
        reasoning=[
            "Dynamic discount formula directly alters customer charges in production."
        ],
    )


def low_risk_signals() -> SignalResponse:
    return SignalResponse(
        signals=[
            LLMSignal(
                file="src/utils.py",
                line_start=2,
                line_end=4,
                category="other",
                severity=1,
                confidence=0.5,
                evidence="Minor log message formatting adjustment.",
            )
        ],
        reasoning=["Cosmetic string formatting change with negligible risk."],
    )


def valid_python_remediation(flag_name: str = "dynamic_discount_v2") -> RemediationResponse:
    return RemediationResponse(
        target_file="src/pricing.py",
        start_line=4,
        end_line=6,
        original_code=(
            "def apply_discount(total: float, tier: str) -> float:\n"
            "    if tier == 'vip':\n"
            "        return total * 0.75"
        ),
        wrapped_code=(
            "def apply_discount(total: float, tier: str) -> float:\n"
            f"    if _flagsmith.get_environment_flags().is_feature_enabled('{flag_name}'):\n"
            "        if tier == 'vip':\n"
            "            return total * 0.75\n"
            "    return total * 0.9"
        ),
        language="python",
        framework="python_server",
        flag_name=flag_name,
        flag_description="Gate new VIP 25% discount calculation behind Flagsmith flag.",
        rollout_mode="dark_launch",
        imports_needed=["from flagsmith import Flagsmith"],
    )


def invalid_syntax_remediation() -> RemediationResponse:
    return RemediationResponse(
        target_file="src/pricing.py",
        start_line=4,
        end_line=6,
        original_code=(
            "def apply_discount(total: float, tier: str) -> float:\n"
            "    if tier == 'vip':\n"
            "        return total * 0.75"
        ),
        wrapped_code="def apply_discount(total: float:\n    return broken(((",
        language="python",
        framework="python_server",
        flag_name="BAD-FLAG-NAME",
        flag_description="Invalid draft to trigger retry.",
        rollout_mode="dark_launch",
        imports_needed=[],
    )

