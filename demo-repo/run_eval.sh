#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
CONFIG_PATH="${1:-$(dirname "$0")/pr_urls.json}"

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "Config file not found: $CONFIG_PATH" >&2
  echo "Copy demo-repo/pr_urls.example.json to demo-repo/pr_urls.json and fill in real PR URLs." >&2
  exit 1
fi

python3 - "$BASE_URL" "$CONFIG_PATH" <<'PY'
import json
import os
import sys
import urllib.request

base_url, config_path = sys.argv[1], sys.argv[2]
token = os.environ.get("FLAGGUARD_ADMIN_TOKEN")

with open(config_path, "r", encoding="utf-8") as f:
    cases = json.load(f)

failures = 0
print(f"{'CASE':26} {'SCORE':>5} {'TIER':>8} {'FLAG':>6} {'STATUS':18} RESULT")
print("-" * 82)

for c in cases:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-FlagGuard-Token"] = token
    req = urllib.request.Request(
        f"{base_url}/api/analyze-pr?wait=true",
        data=json.dumps({"pr_url": c["pr_url"]}).encode(),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        print(f"{c['name']:26} ERROR: {exc}")
        failures += 1
        continue

    tier_ok = data.get("risk_tier") in c["expected_tiers"]
    flag_ok = (
        c.get("expected_requires_flag") is None
        or data.get("requires_flag") == c["expected_requires_flag"]
    )
    passed = tier_ok and flag_ok
    if not passed:
        failures += 1
    print(
        f"{c['name']:26} {str(data.get('risk_score')):>5} "
        f"{str(data.get('risk_tier')):>8} {str(data.get('requires_flag')):>6} "
        f"{str(data.get('status')):18} {'PASS' if passed else 'FAIL'}"
    )

print("-" * 82)
if failures:
    sys.exit(1)
print("All eval cases passed!")
PY

