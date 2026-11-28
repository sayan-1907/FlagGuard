"""
Browser JS/TS SDK wrap template.
Uses the client-side flagsmith package via flagsmith.hasFeature().
"""

TEMPLATE = """\
import flagsmith from 'flagsmith';
// flagsmith.init({{ environmentID: '<ENV_KEY>' }}) must be called at app startup.

if (flagsmith.hasFeature('{flag_name}')) {{
  // ── NEW BEHAVIOUR (gated by '{flag_name}') ───────────────────────────────
  {original_code_indented}
  // ────────────────────────────────────────────────────────────────────────
}} else {{
  // Fallback / old behaviour
}}
"""

IMPORTS = ["import flagsmith from 'flagsmith';"]
SDK_CHECK_PATTERNS = ["from 'flagsmith'", "flagsmith.init", "hasFeature"]

