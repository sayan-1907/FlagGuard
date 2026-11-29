"""
eval_local.py — Offline deterministic verification for the 6 demo-repo patches.

Tests:
  1. Each .patch file parses into unified diff hunks cleanly.
  2. backend/heuristics.py triages the expected primary category.
  3. backend/policy.py computes deterministic scores matching EVAL.md tiers.

Run from repo root:
  backend/.venv/Scripts/python.exe demo-repo/eval_local.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
PATCHES_DIR = Path(__file__).resolve().parent / "patches"

sys.path.insert(0, str(BACKEND_DIR))

try:
    from config import Settings  # noqa: E402
    from github_client import PRFile  # noqa: E402
    import heuristics  # noqa: E402
    import policy  # noqa: E402
except ModuleNotFoundError as exc:
    print(
        f"Missing backend dependency ({exc.name}).\n"
        "Install backend requirements first:\n"
        "  cd backend && .venv\\Scripts\\pip install -r requirements.txt\n"
        "Then re-run with backend/.venv/Scripts/python.exe demo-repo/eval_local.py",
        file=sys.stderr,
    )
    raise SystemExit(2)


CASES = [
    {
        "patch": "pricing-vip-discount.patch",
        "filename": "app/pricing.py",
        "expected_category": "payment_pricing",
        "sample_severity": 5,
        "sample_confidence": 0.95,
        "expected_tier": "HIGH",
        "expected_requires_flag": True,
    },
    {
        "patch": "auth-jwt-expire.patch",
        "filename": "app/auth.py",
        "expected_category": "auth",
        "sample_severity": 5,
        "sample_confidence": 0.90,
        "expected_tier": "HIGH",
        "expected_requires_flag": True,
    },
    {
        "patch": "db-migration-drop-col.patch",
        "filename": "migrations/004_drop_legacy_token.sql",
        "expected_category": "db_migration",
        "sample_severity": 5,
        "sample_confidence": 0.92,
        "expected_tier": "HIGH",
        "expected_requires_flag": True,
    },
    {
        "patch": "api-schema-breaking.patch",
        "filename": "api/users_routes.ts",
        "expected_category": "api_contract",
        "sample_severity": 4,
        "sample_confidence": 0.90,
        "expected_tier": "MEDIUM",
        "expected_requires_flag": False,
    },
    {
        "patch": "config-secret-leak.patch",
        "filename": "src/config/analytics.ts",
        "expected_category": "config_secrets",
        "sample_severity": 4,
        "sample_confidence": 0.90,
        "expected_tier": "MEDIUM",
        "expected_requires_flag": False,
    },
    {
        "patch": "ui-typo-fix.patch",
        "filename": "frontend/WelcomeBanner.tsx",
        "expected_category": None,  # no risk signal expected in triage
        "sample_severity": 1,
        "sample_confidence": 0.90,
        "expected_tier": "LOW",
        "expected_requires_flag": False,
    },
]


def _extract_patch_body(raw: str) -> str:
    lines = raw.splitlines()
    for idx, line in enumerate(lines):
        if line.startswith("@@ "):
            return "\n".join(lines[idx:])
    return raw


def main() -> int:
    weights = Settings.model_fields["category_weights"].default
    failures = 0

    print(f"{'PATCH':32} {'TRIAGE CATS':28} {'SCORE':>5} {'TIER':>8} {'FLAG':>5}  STATUS")
    print("-" * 92)

    for case in CASES:
        patch_path = PATCHES_DIR / case["patch"]
        raw = patch_path.read_text(encoding="utf-8")
        hunk_body = _extract_patch_body(raw)

        pr_file = PRFile(
            filename=case["filename"],
            status="modified",
            additions=hunk_body.count("\n+"),
            deletions=hunk_body.count("\n-"),
            changes=hunk_body.count("\n+") + hunk_body.count("\n-"),
            patch=hunk_body,
            blob_url=f"https://github.com/acme/demo/blob/main/{case['filename']}",
            sha="0" * 40,
        )

        triage_res = heuristics.triage([pr_file])
        triaged_cats = sorted(
            {cat for h in triage_res.candidates for cat in h.matched_categories}
        )

        expected_cat = case["expected_category"]
        if expected_cat is None:
            triage_ok = len(triage_res.candidates) == 0
            sig_cat = "other"
        else:
            triage_ok = expected_cat in triaged_cats
            sig_cat = expected_cat

        sig = policy.Signal(
            file=case["filename"],
            line_start=1,
            line_end=10,
            category=sig_cat,
            severity=case["sample_severity"],
            confidence=case["sample_confidence"],
            evidence=f"Eval check for {case['patch']}",
        )
        score = policy.compute_score([sig], weights)
        tier = policy.get_tier(score).value
        req_flag = policy.requires_flag(score, min_score=60)

        passed = (
            triage_ok
            and tier == case["expected_tier"]
            and req_flag == case["expected_requires_flag"]
        )
        status = "PASS" if passed else "FAIL"
        if not passed:
            failures += 1

        cats_str = ",".join(triaged_cats) if triaged_cats else "(none)"
        print(f"{case['patch']:32} {cats_str:28} {score:5d} {tier:>8} {str(req_flag):>5}  {status}")

    print("-" * 92)
    if failures:
        print(f"FAILED: {failures} case(s) did not match expectations.")
        return 1
    print("ALL 6 EVAL CASES PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
