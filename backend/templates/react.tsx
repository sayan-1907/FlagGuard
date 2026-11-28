"""
React SDK wrap template (TSX/JSX).
Uses the useFlags hook from flagsmith/react.
"""

TEMPLATE = """\
import {{ useFlags }} from 'flagsmith/react';

// Inside your component:
const {{ {flag_name} }} = useFlags(['{flag_name}']);

if ({flag_name}.enabled) {{
  // ── NEW BEHAVIOUR (gated by '{flag_name}') ───────────────────────────────
  {original_code_indented}
  // ────────────────────────────────────────────────────────────────────────
}} else {{
  // Fallback / old behaviour
  return null;
}}
"""

IMPORTS = ["import { useFlags } from 'flagsmith/react';"]
SDK_CHECK_PATTERNS = ["from 'flagsmith/react'", "useFlags", ".enabled"]

