"""
validate.py — Deterministic remediation validation.

Checks:
  1. Flag name matches ^[a-z][a-z0-9_]{2,63}$
  2. Flag name does not collide with existing Flagsmith features
  3. original_code appears verbatim in the target file at head SHA
  4. wrapped_code parses without syntax errors:
       * Python: ast.parse()
       * JS/TS: tree-sitter (falls back to bracket-balance + warning)
       * Other: bracket-balance heuristic + warning

On failure, callers should retry the LLM once with the error message, then
degrade to a report-only proposal (no code suggestion) rather than shipping
bad code.
"""

from __future__ import annotations

import ast
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

FLAG_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")

# ─────────────────────────────────────────────────────────────────────────────
# Result types
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ValidationResult:
    valid: bool
    errors: list[str]        # actionable error strings for LLM retry prompt
    warnings: list[str]      # non-fatal warnings (e.g. fallback parser used)


# ─────────────────────────────────────────────────────────────────────────────
# Flag name validation
# ─────────────────────────────────────────────────────────────────────────────

def validate_flag_name(name: str) -> list[str]:
    """
    Return a list of error strings. Empty list = valid.

    Rules:
      * Must match ^[a-z][a-z0-9_]{2,63}$
      * Must start with a lowercase letter
      * Length 3–64 characters
      * Only lowercase letters, digits, underscores
    """
    errors: list[str] = []
    if not FLAG_NAME_RE.match(name):
        errors.append(
            f"Flag name '{name}' is invalid. "
            "It must match ^[a-z][a-z0-9_]{{2,63}}$ — "
            "start with a lowercase letter, 3–64 chars, only [a-z0-9_]. "
            "Example: 'new_pricing_engine' or 'checkout_v2_flag'."
        )
    return errors


# ─────────────────────────────────────────────────────────────────────────────
# Original code verbatim check
# ─────────────────────────────────────────────────────────────────────────────

def validate_original_code_present(
    original_code: str,
    file_content: str,
    file_path: str,
) -> list[str]:
    """
    Verify that original_code appears verbatim (exact substring) in file_content.

    Args:
        original_code: The code the LLM says it is wrapping.
        file_content:  The file content at head SHA.
        file_path:     Used only in error messages.

    Returns:
        List of error strings. Empty = valid.
    """
    if not original_code:
        return ["original_code is empty — the LLM must provide the exact code being wrapped."]
    if not file_content:
        return [
            f"Could not read file content for '{file_path}' at head SHA — "
            "cannot verify original_code presence."
        ]
    if original_code not in file_content:
        # Give a helpful hint about whitespace/indent issues
        stripped = original_code.strip()
        if stripped and stripped in file_content:
            return [
                f"original_code not found verbatim in '{file_path}'. "
                "The code exists but has leading/trailing whitespace differences. "
                "Return original_code with the EXACT indentation as it appears in the file."
            ]
        return [
            f"original_code not found verbatim in '{file_path}'. "
            "Make sure original_code is copied exactly from the file, "
            "including indentation and line endings. "
            "Do NOT paraphrase or reformat it."
        ]
    return []


# ─────────────────────────────────────────────────────────────────────────────
# Syntax validation
# ─────────────────────────────────────────────────────────────────────────────

def _validate_python_syntax(code: str) -> tuple[bool, str | None]:
    """Return (ok, error_message)."""
    try:
        ast.parse(code)
        return True, None
    except SyntaxError as exc:
        return False, f"Python SyntaxError at line {exc.lineno}: {exc.msg}"


def _validate_js_ts_syntax(code: str, language: str) -> tuple[bool, str | None, bool]:
    """
    Return (ok, error_message, used_fallback).

    Tries tree-sitter first; falls back to bracket-balance on ImportError.
    """
    try:
        if language in ("typescript", "tsx"):
            import tree_sitter_typescript as tsts
            from tree_sitter import Language, Parser
            lang = Language(tsts.language_typescript() if language == "typescript"
                            else tsts.language_tsx())
        else:
            import tree_sitter_javascript as tsjs
            from tree_sitter import Language, Parser
            lang = Language(tsjs.language())

        parser = Parser(lang)
        tree = parser.parse(bytes(code, "utf-8"))
        if tree.root_node.has_error:
            return False, f"tree-sitter parse error in {language} code.", False
        return True, None, False

    except (ImportError, Exception) as exc:
        logger.debug("tree-sitter unavailable (%s); falling back to bracket balance.", exc)
        ok, err = _bracket_balance_heuristic(code)
        return ok, err, True


def _bracket_balance_heuristic(code: str) -> tuple[bool, str | None]:
    """
    Minimal bracket-balance check as a last resort.
    Returns (ok, error_message).
    """
    pairs = {"(": ")", "[": "]", "{": "}"}
    closers = set(pairs.values())
    stack: list[str] = []
    in_string: str | None = None  # ' or "
    i = 0
    while i < len(code):
        ch = code[i]
        # Very simplified string tracking (ignores escapes inside strings)
        if in_string:
            if ch == in_string:
                in_string = None
        elif ch in ('"', "'"):
            in_string = ch
        elif ch in pairs:
            stack.append(pairs[ch])
        elif ch in closers:
            if not stack or stack[-1] != ch:
                return False, f"Unmatched '{ch}' at position {i}."
            stack.pop()
        i += 1

    if stack:
        return False, f"Unclosed delimiter: expected '{stack[-1]}'."
    return True, None


def validate_syntax(
    code: str,
    language: str,
    file_path: str,
) -> tuple[list[str], list[str]]:
    """
    Validate syntax of wrapped_code for a given language.

    Args:
        code:      The wrapped_code string from the LLM.
        language:  Detected language string (python, javascript, typescript, tsx, other).
        file_path: Used in error/warning messages.

    Returns:
        (errors, warnings) — both are lists of strings.
        errors non-empty → validation failed.
        warnings non-empty → non-fatal notes to include in the report.
    """
    if not code:
        return ["wrapped_code is empty — the LLM must return the wrapped version of the code."], []

    lang = language.lower()
    errors: list[str] = []
    warnings: list[str] = []

    if lang == "python":
        ok, err = _validate_python_syntax(code)
        if not ok:
            errors.append(f"Syntax error in wrapped_code for '{file_path}': {err}")

    elif lang in ("javascript", "typescript", "tsx", "jsx"):
        actual_lang = "tsx" if lang == "jsx" else lang
        ok, err, used_fallback = _validate_js_ts_syntax(code, actual_lang)
        if not ok:
            errors.append(f"Parse error in wrapped_code for '{file_path}': {err}")
        if used_fallback:
            warnings.append(
                f"tree-sitter not available for {lang}; used bracket-balance heuristic "
                f"for '{file_path}'. Install tree-sitter-{lang.replace('tsx','typescript')} "
                "for full syntax validation."
            )
    else:
        # Generic bracket balance for Go, Ruby, Java, etc.
        ok, err = _bracket_balance_heuristic(code)
        if not ok:
            errors.append(f"Bracket-balance error in wrapped_code for '{file_path}': {err}")
        warnings.append(
            f"No dedicated parser for language '{language}'; used bracket-balance heuristic. "
            "Review wrapped_code carefully."
        )

    return errors, warnings


# ─────────────────────────────────────────────────────────────────────────────
# Full remediation validation
# ─────────────────────────────────────────────────────────────────────────────

def validate_remediation(
    *,
    flag_name: str,
    original_code: str,
    wrapped_code: str,
    language: str,
    target_file: str,
    file_content: str,
    existing_flag_names: list[str],
) -> ValidationResult:
    """
    Run all validation checks on the LLM's remediation output.

    Args:
        flag_name:          Proposed flag name.
        original_code:      Code the LLM says it is wrapping.
        wrapped_code:       Code the LLM produced as the flag-gated version.
        language:           Detected language (python|javascript|typescript|tsx|other).
        target_file:        Path of the file being modified.
        file_content:       Full file content at head SHA.
        existing_flag_names: Lower-cased names of existing Flagsmith features.

    Returns:
        ValidationResult with valid=True iff ALL checks pass.
    """
    all_errors: list[str] = []
    all_warnings: list[str] = []

    # 1. Flag name format
    name_errors = validate_flag_name(flag_name)
    all_errors.extend(name_errors)

    # 2. Flag name collision (case-insensitive)
    if not name_errors:  # only check if name is syntactically valid
        lower_existing = {n.lower() for n in existing_flag_names}
        if flag_name.lower() in lower_existing:
            all_errors.append(
                f"Flag name '{flag_name}' already exists in Flagsmith (case-insensitive match). "
                "Choose a different name or accept the suggested suffixed name shown in the approval gate."
            )

    # 3. original_code present verbatim
    orig_errors = validate_original_code_present(original_code, file_content, target_file)
    all_errors.extend(orig_errors)

    # 4. wrapped_code syntax
    syn_errors, syn_warnings = validate_syntax(wrapped_code, language, target_file)
    all_errors.extend(syn_errors)
    all_warnings.extend(syn_warnings)

    return ValidationResult(
        valid=len(all_errors) == 0,
        errors=all_errors,
        warnings=all_warnings,
    )


def build_retry_prompt(validation_result: ValidationResult) -> str:
    """Format validation errors into a retry prompt for the LLM."""
    lines = ["The previous remediation failed validation. Fix ALL of the following errors:\n"]
    for i, err in enumerate(validation_result.errors, 1):
        lines.append(f"{i}. {err}")
    lines.append(
        "\nReturn ONLY the corrected JSON. Do not add explanations outside the JSON structure."
    )
    return "\n".join(lines)

