"""
heuristics.py — Deterministic path and regex triage.

Analyses PRFile objects from the GitHub client and returns CandidateHunk
objects: contiguous diff hunks that match at least one category signal.

Lane 1 (autonomous, read-only). No LLM, no IO, no side effects.
Same input always produces the same output.

The returned `prior` biases the LLM signal-extraction prompt but does NOT
set the final risk score — that is policy.py's job after LLM analysis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import NamedTuple

from github_client import PRFile

# ─────────────────────────────────────────────────────────────────────────────
# Signal patterns per category
# ─────────────────────────────────────────────────────────────────────────────

class _Pattern(NamedTuple):
    regex: re.Pattern
    signal_name: str


def _p(pattern: str, signal: str, flags: int = re.IGNORECASE) -> _Pattern:
    return _Pattern(re.compile(pattern, flags), signal)


SIGNAL_PATTERNS: dict[str, list[_Pattern]] = {
    "auth": [
        _p(r"\b(login|logout|sign[\s_]?in|sign[\s_]?out)\b", "auth_flow"),
        _p(r"\b(jwt|bearer_token|access_token|refresh_token|id_token)\b", "jwt_token"),
        _p(r"\b(oauth|saml|sso|oidc|openid)\b", "federated_auth"),
        _p(r"\b(password|passwd|credential|secret_key)\b", "credential_handling"),
        _p(r"\b(permission|role|rbac|acl|authorize|authoriz|is_admin|is_staff|has_role)\b", "authz"),
        _p(r"\b(session|cookie|csrf|xsrf)\b", "session_mgmt"),
        _p(r"\b(mfa|totp|2fa|two[\s_]?factor)\b", "mfa"),
        _p(r"\bverify[\s_]?token\b|\bdecode[\s_]?token\b", "token_verify"),
    ],
    "payment_pricing": [
        _p(r"\b(payment|billing|invoice|charge|refund|chargeback)\b", "payment_flow"),
        _p(r"\b(stripe|braintree|paypal|square|adyen|checkout\.com)\b", "payment_provider"),
        _p(r"\b(price|pricing|plan|tier|subscription|entitlement)\b", "pricing"),
        _p(r"\b(discount|coupon|promo|voucher|promocode)\b", "discount"),
        _p(r"\b(cart|checkout|basket|order[\s_]?total|subtotal)\b", "checkout_flow"),
        _p(r"\b(tax|vat|gst|duty)\b", "tax_calc"),
        _p(r"\b(trial|freemium|upgrade|downgrade)\b", "plan_change"),
        _p(r"\b(revenue|mrr|arr|ltv|churn)\b", "revenue_metric"),
    ],
    "db_migration": [
        _p(r"\balter\s+table\b", "ddl_alter"),
        _p(r"\bcreate\s+table\b", "ddl_create"),
        _p(r"\bdrop\s+(table|column|index|constraint)\b", "ddl_drop"),
        _p(r"\b(add|drop)[\s_]column\b", "column_change"),
        _p(r"\bADD\s+CONSTRAINT\b|\bDROP\s+CONSTRAINT\b", "constraint_change"),
        _p(r"\b(migration|migrate|schema[\s_]?change|flyway|liquibase|alembic)\b", "migration_tool"),
        _p(r"\bop\.(add|remove|alter)[\s_]?(column|table|index)\b", "alembic_op"),
        _p(r"\bRunPython\b|\bRunSQL\b", "django_migration_op"),
    ],
    "db_query": [
        _p(r"\b(SELECT|INSERT\s+INTO|UPDATE\s+\w|DELETE\s+FROM)\b", "raw_sql"),
        _p(r"\bexecute\s*\(|\.raw\s*\(|\.query\s*\(", "raw_query_exec"),
        _p(r"\b(cursor|fetchall|fetchone|executemany)\b", "cursor_op"),
        _p(r"\b(orm|queryset|filter\(|annotate\(|aggregate\()\b", "orm_op"),
        _p(r"\b(transaction|commit|rollback|savepoint)\b", "db_transaction"),
        _p(r"\bN\+1\b|\.all\(\)\.filter\(|select_related|prefetch_related", "n_plus_1_risk"),
    ],
    "api_contract": [
        _p(r"\b(openapi|swagger|proto|grpc|graphql|rest[\s_]?api)\b", "api_spec"),
        _p(r"\b(@app\.(get|post|put|patch|delete)|router\.(get|post|put|patch|delete))\b",
           "route_def"),
        _p(r"\b(BaseModel|Schema|Serializer|RequestBody|ResponseModel)\b", "schema_change"),
        _p(r"\b(deprecated|breaking[\s_]?change|api[\s_]?version|v[0-9]+/)\b", "breaking_change"),
        _p(r"\b(Content-Type|Accept|Authorization)\b", "http_header"),
        _p(r"\"(version|apiVersion)\"\s*:", "api_version_field"),
    ],
    "critical_ui": [
        _p(r"\b(checkout|payment[\s_]?form|credit[\s_]?card|card[\s_]?number)\b", "payment_ui"),
        _p(r"\b(login[\s_]?form|signup[\s_]?form|register[\s_]?form|auth[\s_]?form)\b", "auth_ui"),
        _p(r"\b(confirm[\s_]?dialog|modal|onboard|wizard|step[\s_]?form)\b", "critical_flow_ui"),
        _p(r"\bfatal[\s_]?error|error[\s_]?boundary|500[\s_]?page|maintenance[\s_]?mode\b",
           "error_ui"),
        _p(r"\b(accessibility|aria[\s_]?label|role=\"button\"|tabIndex)\b", "a11y"),
        _p(r"\b(CSP|Content[\s_]?Security[\s_]?Policy|X-Frame-Options|HSTS)\b", "security_header"),
    ],
    "config_secrets": [
        _p(r"\b(api[\s_]?key|api_secret|client_secret|private[\s_]?key|secret[\s_]?key)\b",
           "secret_field"),
        _p(r"\b(\.env|dotenv|environ\[|os\.getenv|process\.env)\b", "env_var_access"),
        _p(r"\"(password|secret|token|key|credential|api_key)\"", "config_field_name"),
        _p(r"\b(vault|secret[\s_]?manager|ssm[\s_]?parameter|kms)\b", "secrets_manager"),
        _p(r"['\"][A-Za-z0-9_\-]{20,}['\"]", "potential_hardcoded_secret"),
        _p(r"\b(encryption|decrypt|encrypt|cipher|aes|rsa|hash[\s_]?password)\b", "crypto_op"),
    ],
}

# Path-level signals: if the file path matches, add a category prior
PATH_SIGNALS: list[tuple[re.Pattern, str, float]] = [
    (re.compile(r"auth|login|logout|session|oauth|sso", re.I), "auth", 0.6),
    (re.compile(r"payment|billing|invoice|checkout|stripe|cart", re.I), "payment_pricing", 0.7),
    (re.compile(r"migration|migrate|schema", re.I), "db_migration", 0.8),
    (re.compile(r"models?/|entities?/|orm/|repository", re.I), "db_query", 0.4),
    (re.compile(r"route|api|endpoint|controller|handler|view", re.I), "api_contract", 0.4),
    (re.compile(r"secret|credential|vault|\.env", re.I), "config_secrets", 0.7),
    (re.compile(r"pricing|plan|subscription|tier|quota", re.I), "payment_pricing", 0.6),
    (re.compile(r"permission|rbac|role|policy|access", re.I), "auth", 0.5),
]

# Category weights mirror config defaults (used only for prior computation here;
# the authoritative weights come from policy.py / the DB at score time)
_CATEGORY_PRIOR_WEIGHT: dict[str, float] = {
    "auth": 0.9,
    "payment_pricing": 0.9,
    "db_migration": 0.9,
    "api_contract": 0.7,
    "critical_ui": 0.6,
    "config_secrets": 0.6,
    "db_query": 0.5,
    "other": 0.2,
}


# ─────────────────────────────────────────────────────────────────────────────
# Output types
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class CandidateHunk:
    """A contiguous diff hunk that matched at least one category signal."""

    file: str
    patch: str                        # raw unified-diff hunk text
    line_start: int                   # first NEW-side line in this hunk
    line_end: int                     # last NEW-side line in this hunk
    matched_categories: list[str]     # e.g. ["auth", "db_query"]
    matched_signals: list[str]        # human-readable signal names
    prior: float                      # 0.0–1.0 prior confidence from heuristics
    path_matched: bool = False        # True if path-level signal fired


@dataclass
class TriageResult:
    """Output of the triage step."""

    candidates: list[CandidateHunk]
    skipped_files: list[str]          # files skipped by heuristics (not by should_skip_file)
    total_files_examined: int
    has_candidates: bool

    @property
    def top_categories(self) -> list[str]:
        """Distinct categories across all candidates, sorted by frequency."""
        from collections import Counter
        cats: list[str] = []
        for c in self.candidates:
            cats.extend(c.matched_categories)
        return [cat for cat, _ in Counter(cats).most_common()]


# ─────────────────────────────────────────────────────────────────────────────
# Patch parser
# ─────────────────────────────────────────────────────────────────────────────

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _split_patch_into_hunks(patch: str) -> list[tuple[int, int, str]]:
    """
    Split a unified diff patch into (new_start, new_end, hunk_text) tuples.
    new_start and new_end are 1-based line numbers on the NEW (right) side.
    """
    hunks: list[tuple[int, int, str]] = []
    if not patch:
        return hunks

    current_hunk_lines: list[str] = []
    current_start = 0
    current_new_line = 0

    for raw_line in patch.splitlines(keepends=True):
        m = _HUNK_HEADER.match(raw_line)
        if m:
            # Flush previous hunk
            if current_hunk_lines and current_start > 0:
                end = max(current_start, current_new_line - 1)
                hunks.append((current_start, end, "".join(current_hunk_lines)))
            current_start = int(m.group(1))
            current_new_line = current_start
            current_hunk_lines = [raw_line]
        else:
            current_hunk_lines.append(raw_line)
            # Track new-side line counter: '+' and ' ' lines advance it
            first_char = raw_line[0] if raw_line else " "
            if first_char in ("+", " "):
                current_new_line += 1

    # Flush last hunk
    if current_hunk_lines and current_start > 0:
        end = max(current_start, current_new_line - 1)
        hunks.append((current_start, end, "".join(current_hunk_lines)))

    return hunks


def extract_right_side_lines(patch: str) -> set[int]:
    """
    Parse a unified diff patch and return all 1-based line numbers present
    on the RIGHT (new) side of the diff (added '+' and context ' ' lines).

    GitHub PR review suggestion comments can only anchor to lines in this set.
    """
    right_lines: set[int] = set()
    if not patch:
        return right_lines

    current_new_line = 0
    in_hunk = False

    for raw_line in patch.splitlines():
        m = _HUNK_HEADER.match(raw_line)
        if m:
            current_new_line = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if raw_line.startswith("+") or raw_line.startswith(" "):
            right_lines.add(current_new_line)
            current_new_line += 1
        elif raw_line.startswith("\\"):
            # "\ No newline at end of file" — does not advance line number
            continue
        # '-' lines are LEFT-side only and do not advance current_new_line

    return right_lines


# ─────────────────────────────────────────────────────────────────────────────
# Core triage function
# ─────────────────────────────────────────────────────────────────────────────

def _compute_prior(categories: list[str]) -> float:
    """
    Compute a combined prior from a set of matched categories.
    Uses the same probabilistic formula as the full scorer to stay consistent.
    """
    if not categories:
        return 0.0
    product = 1.0
    for cat in set(categories):
        w = _CATEGORY_PRIOR_WEIGHT.get(cat, 0.2)
        product *= 1 - w * 0.6  # assume medium severity/confidence for prior
    return round(1 - product, 3)


def triage(files: list[PRFile]) -> TriageResult:
    """
    Deterministic triage of PR diff files.

    For each file:
      1. Check path against PATH_SIGNALS.
      2. Split patch into hunks; check each hunk's added/modified lines against
         SIGNAL_PATTERNS.
      3. Build CandidateHunk for every hunk that matched something.

    Args:
        files: List of PRFile objects from the GitHub client. Skipped/binary
               files should already be filtered out by should_skip_file().

    Returns:
        TriageResult with all matched candidate hunks.
    """
    candidates: list[CandidateHunk] = []
    skipped_files: list[str] = []

    for f in files:
        if not f.patch:
            skipped_files.append(f.filename)
            continue

        # --- Path-level signals ---
        path_categories: list[str] = []
        for path_re, cat, _ in PATH_SIGNALS:
            if path_re.search(f.filename):
                path_categories.append(cat)

        # --- Hunk-level signals ---
        hunks = _split_patch_into_hunks(f.patch)
        if not hunks:
            skipped_files.append(f.filename)
            continue

        for hunk_start, hunk_end, hunk_text in hunks:
            # Only scan lines that are added or context (not removed lines)
            scannable = "\n".join(
                line[1:] for line in hunk_text.splitlines()
                if line and line[0] in ("+", " ")
            )

            matched_cats: list[str] = list(path_categories)  # inherit path signals
            matched_signals: list[str] = []

            for category, patterns in SIGNAL_PATTERNS.items():
                for pat, sig_name in patterns:
                    if pat.search(scannable):
                        if category not in matched_cats:
                            matched_cats.append(category)
                        if sig_name not in matched_signals:
                            matched_signals.append(sig_name)

            if matched_cats:
                prior = _compute_prior(matched_cats)
                candidates.append(
                    CandidateHunk(
                        file=f.filename,
                        patch=hunk_text,
                        line_start=hunk_start,
                        line_end=hunk_end,
                        matched_categories=matched_cats,
                        matched_signals=matched_signals,
                        prior=prior,
                        path_matched=bool(path_categories),
                    )
                )

    return TriageResult(
        candidates=candidates,
        skipped_files=skipped_files,
        total_files_examined=len(files),
        has_candidates=bool(candidates),
    )


def summarise_triage(result: TriageResult) -> str:
    """Return a one-line human-readable summary for trace logs."""
    n = len(result.candidates)
    cats = ", ".join(result.top_categories[:4]) or "none"
    return (
        f"{n} candidate hunk(s) across {result.total_files_examined} file(s); "
        f"top categories: [{cats}]"
    )

