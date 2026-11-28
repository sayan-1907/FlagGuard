"""
Python server SDK wrap template.
Used as: templates/loader.py reads this and injects it into LLM prompts.
The LLM generates wrapped_code using this pattern.
"""

TEMPLATE = """\
from flagsmith import Flagsmith

# Assumes a Flagsmith instance is available as `_flagsmith`.
# If not yet initialised in this module, add:
#   _flagsmith = Flagsmith(environment_key=os.environ["FLAGSMITH_ENVIRONMENT_KEY"])

if _flagsmith.get_environment_flags().is_feature_enabled("{flag_name}"):
    # ── NEW BEHAVIOUR (gated by '{flag_name}') ───────────────────────────────
{original_code_indented}
    # ────────────────────────────────────────────────────────────────────────
else:
    # Fallback / old behaviour
    pass
"""

IMPORTS = ["from flagsmith import Flagsmith"]
SDK_CHECK_PATTERNS = ["from flagsmith import", "Flagsmith(", "get_environment_flags"]

