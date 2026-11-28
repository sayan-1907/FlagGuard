"""
Node.js server SDK wrap template (TypeScript/JavaScript).
"""

TEMPLATE = """\
import flagsmith from 'flagsmith-nodejs';
// flagsmith must be initialised with environmentKey at app startup.
// import flagsmith from 'flagsmith-nodejs'; already called at module level.

const flags = await flagsmith.getEnvironmentFlags();
if (flags.isFeatureEnabled('{flag_name}')) {{
  // ── NEW BEHAVIOUR (gated by '{flag_name}') ─────────────────────────────
  {original_code_indented}
  // ─────────────────────────────────────────────────────────────────────
}} else {{
  // Fallback / old behaviour
}}
"""

IMPORTS = ["import flagsmith from 'flagsmith-nodejs';"]
SDK_CHECK_PATTERNS = ["flagsmith-nodejs", "getEnvironmentFlags", "isFeatureEnabled"]

