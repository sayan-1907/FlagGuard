# FlagGuard

> **AI PR Risk Reviewer + Flagsmith Safety Wrapper**  
> *"LLM proposes, code disposes."*

FlagGuard autonomously analyses a GitHub PR, scores its deployment risk, and—after a **human approval gate**—creates a Flagsmith feature flag and posts a PR review with a code-wrapping suggestion. Every action is audited and reversible.

---

## Architecture at a glance

```text
PR URL → [GitHub client] → diff + file contents
       → [Heuristics]    → candidate hunks (deterministic)
       → [LLM]           → structured signals (read-only)
       → [Policy]        → risk score + tier (deterministic)
       → [LLM]           → remediation draft (read-only)
       → [Validate]      → syntax + flag-name check (deterministic)
       → ⏸  APPROVAL GATE
       → [Executor]      → Flagsmith flag + env states + GitHub review
       → [Audit log]     → soft/hard rollback
```

- **Lane 1 (autonomous, read-only):** fetch, triage, analyse, score, draft, validate.
- **Lane 2 (human gate):** every write to Flagsmith or GitHub requires explicit approval.

---

## Quickstart

### 1. Prerequisites

- Python 3.11+
- Node 20+ (for the frontend)
- A Flagsmith account (SaaS — supports both **legacy** and **Feature Versioning v2** environments)
- A GitHub fine-grained PAT (Pull requests R/W, Contents R, Metadata R)
- A Gemini API key (or OpenAI API key)

### 2. Configure

```bash
cd backend
cp ../.env.example .env
# Edit .env — the verify script will walk you through Flagsmith values
```

### 3. Install & run the backend

```bash
cd backend
python -m venv .venv

# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
python scripts/verify_credentials.py
python main.py
# or: uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

- Health check: `http://127.0.0.1:8000/api/health` (`?deep=true` for live checks)
- API docs: `http://127.0.0.1:8000/docs`
- Unit & integration tests: `pytest -v` (from `backend/`)

### 4. Install & run the frontend

```bash
cd frontend
cp .env.example .env   # optional; Vite proxies /api to 127.0.0.1:8000
npm install
npm run dev            # opens http://localhost:5173
```

### 5. Run the evaluation set (`demo-repo/`)

See [demo-repo/EVAL.md](demo-repo/EVAL.md) for the 6 synthetic diffs (`payment_pricing`, `auth`, `db_migration`, `api_contract`, `config_secrets`, and a low-risk typo fix).

```powershell
# Offline deterministic triage + scoring check (requires backend venv):
.\backend\.venv\Scripts\python.exe .\demo-repo\eval_local.py

# Live end-to-end API eval against 6 GitHub PRs:
.\demo-repo\run_eval.ps1 -ConfigPath .\demo-repo\pr_urls.json
```

---

## 3-Minute Demo Script

1. **Preflight & Policy Lock:** Show `http://localhost:5173` — point out the green health badge (`FlagGuard v0.2.0`) and open **Policy** to show `Production lock: ALWAYS ON` (server-enforced; `PUT /api/policy` with `production_lock=false` returns `403`).
2. **Low-Risk Fast Path:** Paste a typo-fix PR URL → live SSE trace streams through `fetch_pr` → `triage` → `score` → lands on `SAFE_NO_ACTION` (`LOW`, zero flags created, optional `"Low risk"` comment button).
3. **High-Risk PR & Approval Gate:** Paste a pricing/auth PR URL → scores `HIGH` (`>= 70`) → generates a Flagsmith flag + framework SDK wrapper diff → pauses at `PENDING_APPROVAL`.
4. **Approve & Execute Saga:** Review the side-by-side diff in **Remediation**, keep `dark_launch` (Dev ON, Prod OFF), click **Approve & Execute**. Show the Flagsmith feature created with per-env states and the GitHub PR review suggestion posted.
5. **Audit & Rollback:** Open **Audit Log** and click **Soft Rollback** → flag disables across all environments and the PR summary comment updates with a rollback notice.

---

## Project structure

```text
FlagGuard/
├── .env.example                  # Template — copy to backend/.env
├── README.md
├── backend/
│   ├── requirements.txt
│   ├── main.py                   # FastAPI app + routes
│   ├── config.py                 # Pydantic-settings; redacts secrets in logs
│   ├── models.py                 # SQLAlchemy ORM + state machine
│   ├── schemas.py                # Pydantic v2 request/response schemas
│   ├── database.py               # Async engine, session factory, init_db
│   ├── trace.py                  # Trace event helpers + SSE queue
│   ├── agent.py                  # Pipeline orchestrator
│   ├── heuristics.py             # Deterministic path/regex triage
│   ├── policy.py                 # Scoring formula + tier logic
│   ├── validate.py               # Syntax + flag-name validation
│   ├── llm_client.py             # Gemini/OpenAI structured output
│   ├── flagsmith_client.py       # Flagsmith Management API client (v1 + v2)
│   ├── github_client.py          # GitHub REST API client
│   ├── executor.py               # Saga executor + rollback
│   ├── templates/                # Per-framework SDK wrap templates
│   ├── scripts/
│   │   └── verify_credentials.py # Interactive credential verifier
│   └── tests/                    # pytest + respx test suite
├── frontend/                     # React 18 + TypeScript + Vite + Tailwind 3
└── demo-repo/                    # Multi-language sample repo + 6-diff eval set
```

---

## Scoring formula

```text
score = round(100 × (1 − Π(1 − w[category] × severity/5 × confidence)))
```

| Category | Weight |
|---|---|
| `auth` | 0.9 |
| `payment_pricing` | 0.9 |
| `db_migration` | 0.9 |
| `api_contract` | 0.7 |
| `critical_ui` | 0.6 |
| `config_secrets` | 0.6 |
| `db_query` | 0.5 |
| `other` | 0.2 |

- **Risk tiers:** **LOW** `< 40` · **MEDIUM** `40–69` · **HIGH** `≥ 70`
- `requires_flag` is `true` when `score ≥ POLICY_MIN_SCORE` (default `60`).

---

## Rollout modes

| Mode | Dev | Prod | Use case |
|---|---|---|---|
| `dark_launch` *(default)* | ON | OFF | New code path dormant in production |
| `kill_switch` | ON | ON | Flag-off reverts to old behaviour |

> **Note:** `"dark_launch"` ≠ `"kill_switch"`.  
> Creating a flag affects **all** environments simultaneously — it is a production-affecting write requiring human approval.

---

## State machine

```text
ANALYZING ──→ SAFE_NO_ACTION
            ├→ PENDING_APPROVAL ──→ EXECUTING ──→ EXECUTED ──→ ROLLED_BACK
            │                   ├→ REJECTED
            │                   └→ STALE
            └→ FAILED_ANALYSIS
                                     EXECUTING ──→ PARTIAL_FAILURE ──→ EXECUTED
                                                                     └→ ROLLED_BACK
```

Illegal transitions raise `InvalidTransitionError` and are never silently swallowed.

---

## Security

- Backend binds to `127.0.0.1` only (local deployment).
- CORS restricted to `localhost:5173` and `localhost:8000`.
- Optional `X-FlagGuard-Token` header protects all mutating endpoints.
- Secrets never appear in logs, traces, or API responses.
- Production lock (`production_lock=true`) is enforced server-side; `PUT /api/policy` rejects any attempt to disable it.
