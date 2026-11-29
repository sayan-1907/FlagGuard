# FlagGuard Evaluation Set (6 Synthetic Diffs)

This folder contains a realistic multi-language sample codebase (`app/`, `api/`, `migrations/`, `src/`, `frontend/`) and **6 synthetic unified-diff patches** (`patches/*.patch`) representing common production PR risk profiles.

## Expected Evaluation Matrix

Default scoring weights (`backend/config.py`):
- `auth`: `0.90` | `payment_pricing`: `0.90` | `db_migration`: `0.90`
- `api_contract`: `0.70` | `critical_ui`: `0.60` | `config_secrets`: `0.60`
- `db_query`: `0.50` | `other`: `0.20`
- Thresholds: `LOW < 40`, `MEDIUM 40–69`, `HIGH >= 70`, `min_score (requires_flag) = 60`

| # | Patch File | Target File | Category | Expected Score | Expected Tier | Flag Required? | Expected Status | Recommended Rollout Mode |
|---|---|---|---|---:|---|---|---|---|
| 1 | `patches/pricing-vip-discount.patch` | `app/pricing.py` | `payment_pricing` | 75–95 | **HIGH** | Yes (`>= 60`) | `PENDING_APPROVAL` | `dark_launch` (or `kill_switch`) |
| 2 | `patches/auth-jwt-expire.patch` | `app/auth.py` | `auth` | 72–95 | **HIGH** | Yes (`>= 60`) | `PENDING_APPROVAL` | `kill_switch` / `dark_launch` |
| 3 | `patches/db-migration-drop-col.patch` | `migrations/004_drop_legacy_token.sql` | `db_migration` | 75–95 | **HIGH** | Yes (`>= 60`) | `PENDING_APPROVAL` | `dark_launch` (gate migration) |
| 4 | `patches/api-schema-breaking.patch` | `api/users_routes.ts` | `api_contract` | 40–69 | **MEDIUM** | No (`< 60`, unless multi-signal) | `SAFE_NO_ACTION` (or `PENDING_APPROVAL` if score >= 60) | `dark_launch` (versioned endpoint) |
| 5 | `patches/config-secret-leak.patch` | `src/config/analytics.ts` | `config_secrets` | 40–69 | **MEDIUM** | No (`< 60`, warns on secret) | `SAFE_NO_ACTION` (or `PENDING_APPROVAL` if score >= 60) | Remove secret / gate behind config |
| 6 | `patches/ui-typo-fix.patch` | `frontend/WelcomeBanner.tsx` | `other` | 0–15 | **LOW** | No (`< 40`) | `SAFE_NO_ACTION` | None (fast path) |

## Running Evaluations

### Option A — Local Deterministic Check (No GitHub PRs or API keys required)

Validates that `backend/heuristics.py` detects the expected triage categories on all 6 `.patch` files and that `backend/policy.py` produces deterministic scores in the expected tiers:

```powershell
# Using your backend venv Python
.\backend\.venv\Scripts\python.exe .\demo-repo\eval_local.py
```

### Option B — End-to-End API Eval (`POST /api/analyze-pr?wait=true`)

1. Push the baseline files in `demo-repo/` to a GitHub repo allowlisted in `GITHUB_ALLOWED_REPOS`.
2. Open 6 PRs (one per patch using `git apply demo-repo/patches/<name>.patch`).
3. Copy `demo-repo/pr_urls.example.json` to `demo-repo/pr_urls.json` and fill in your 6 PR URLs.
4. Start the backend (`uvicorn main:app --host 127.0.0.1 --port 8000`) and run:

**PowerShell:**
```powershell
.\demo-repo\run_eval.ps1 -ConfigPath .\demo-repo\pr_urls.json
```

**Bash:**
```bash
./demo-repo/run_eval.sh ./demo-repo/pr_urls.json
```

