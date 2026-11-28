"""
templates/loader.py — Template loader and framework detector.

Provides:
  * get_template(language, framework) → template string
  * get_sdk_imports(language, framework) → list of import strings
  * sdk_already_present(content, language, framework) → bool
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

_TEMPLATES_DIR = Path(__file__).parent


def _load(filename: str) -> dict:
    """Import a template file as a module and return its module dict."""
    path = _TEMPLATES_DIR / filename
    # Simple: exec the file content and collect TEMPLATE, IMPORTS, SDK_CHECK_PATTERNS
    ns: dict = {}
    exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), ns)  # noqa: S102
    return ns


_CACHE: dict[str, dict] = {}


def _get_module(filename: str) -> dict:
    if filename not in _CACHE:
        _CACHE[filename] = _load(filename)
    return _CACHE[filename]


def get_template(language: str, framework: str) -> str:
    """
    Return the SDK wrap template string for a given language/framework.

    Falls back to python_server for unknown combinations.
    """
    lang = language.lower()
    fw = framework.lower()

    if lang == "python":
        return _get_module("python_server.py")["TEMPLATE"]
    if "react" in fw or lang in ("tsx", "jsx"):
        return _get_module("react.tsx")["TEMPLATE"]
    if lang in ("typescript", "javascript") and "node" in fw:
        return _get_module("node_server.ts")["TEMPLATE"]
    if lang in ("typescript", "javascript"):
        return _get_module("browser_js.ts")["TEMPLATE"]

    # Fallback: Python template as generic reference
    return _get_module("python_server.py")["TEMPLATE"]


def get_sdk_imports(language: str, framework: str) -> list[str]:
    """Return the list of import statements needed for the SDK."""
    lang = language.lower()
    fw = framework.lower()

    if lang == "python":
        return _get_module("python_server.py")["IMPORTS"]
    if "react" in fw or lang in ("tsx", "jsx"):
        return _get_module("react.tsx")["IMPORTS"]
    if lang in ("typescript", "javascript") and "node" in fw:
        return _get_module("node_server.ts")["IMPORTS"]
    if lang in ("typescript", "javascript"):
        return _get_module("browser_js.ts")["IMPORTS"]
    return []


def sdk_already_present(content: str, language: str, framework: str) -> bool:
    """
    Return True if the file content already contains the Flagsmith SDK.
    Used to generate a warning if the SDK is not yet a dependency.
    """
    lang = language.lower()
    fw = framework.lower()

    if lang == "python":
        patterns = _get_module("python_server.py")["SDK_CHECK_PATTERNS"]
    elif "react" in fw or lang in ("tsx", "jsx"):
        patterns = _get_module("react.tsx")["SDK_CHECK_PATTERNS"]
    elif lang in ("typescript", "javascript") and "node" in fw:
        patterns = _get_module("node_server.ts")["SDK_CHECK_PATTERNS"]
    elif lang in ("typescript", "javascript"):
        patterns = _get_module("browser_js.ts")["SDK_CHECK_PATTERNS"]
    else:
        return False

    content_lower = content.lower()
    return any(p.lower() in content_lower for p in patterns)

