# FlagGuard

> **AI PR Risk Reviewer + Flagsmith Safety Wrapper**  
> _"LLM proposes, code disposes."_

FlagGuard autonomously analyses a GitHub PR, scores its deployment risk, and—after a **human approval gate**—creates a Flagsmith feature flag and posts a PR review with a code-wrapping suggestion. Every action is audited and reversible.

---

## Architecture at a glance

```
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

**Lane 1 (autonomous, read-only):** fetch, triage, analyse, score, draft, validate.  
**Lane 2 (human gate):** every write to Flagsmith or GitHub requires explicit approval.

---

## Quickstart

### 1. Prerequisites

- Python 3.11+
- Node 20+ (for the frontend, Step 4)
- A Flagsmith account (SaaS, versioning **off** on your project environments)
- A GitHub fine-grained PAT (Pull requests R/W, Contents R, Metadata R)
- A Gemini API key (or OpenAI key)

### 2. Configure

```bash
cd backend
cp ../.env.example .env
# Edit .env — the verify script will walk you through Flagsmith values
```

### 3. Install backend dependencies

```bash
cd backend
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

### 4. Verify credentials (Step 2)

```bash
python scripts/verify_credentials.py
```

The script checks every token, lists your Flagsmith environments, runs a
preflight versioning check, and performs a create-then-delete self-test with a
`flagguard_selftest_<ts>` flag. Add `--post-test <PR-URL>` to also post a test
comment on a sandbox PR.

### 5. Start the backend

```bash
cd backend
python main.py
# or: uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

Health check: http://127.0.0.1:8000/api/health  
API docs: http://127.0.0.1:8000/docs

---

## Project structure

```
flagguard/
├── .env.example                  # Template — copy to .env
├── README.md
├── backend/
│   ├── requirements.txt
│   ├── main.py                   # FastAPI app + routes
│   ├── config.py                 # Pydantic-settings; redacts secrets in logs
│   ├── models.py                 # SQLAlchemy ORM + state machine + Pydantic schemas
│   ├── database.py               # Async engine, session factory, init_db
│   ├── trace.py                  # Trace event helpers + SSE queue
│   ├── agent.py                  # Pipeline orchestrator (Step 3)
│   ├── heuristics.py             # Deterministic path/regex triage (Step 3)
│   ├── policy.py                 # Scoring formula + tier logic (Step 3)
│   ├── validate.py               # Syntax + flag-name validation (Step 3)
│   ├── llm_client.py             # Gemini/OpenAI structured output (Step 3)
│   ├── flagsmith_client.py       # Flagsmith Management API (Step 2)
│   ├── github_client.py          # GitHub REST API (Step 2)
│   ├── executor.py               # Saga executor + rollback (Step 3)
│   ├── templates/                # Per-framework SDK wrap templates (Step 3)
│   ├── scripts/
│   │   └── verify_credentials.py # Interactive credential verifier (Step 2)
│   └── tests/                    # pytest + respx (Step 3)
├── frontend/                     # React 18 + Vite + Tailwind (Step 4)
└── demo-repo/                    # TS/React + Python demo PRs (Step 5)
```

---

## Scoring formula

```
score = round(100 × (1 − Π(1 − w[category] × severity/5 × confidence)))
```

| Category | Weight |
|---|---|
| auth | 0.9 |
| payment_pricing | 0.9 |
| db_migration | 0.9 |
| api_contract | 0.7 |
| critical_ui | 0.6 |
| config_secrets | 0.6 |
| db_query | 0.5 |
| other | 0.2 |

Risk tiers: **LOW** < 40 · **MEDIUM** 40–69 · **HIGH** ≥ 70  
`requires_flag` when score ≥ `POLICY_MIN_SCORE` (default 60).

---

## Rollout modes

| Mode | Dev | Prod | Use case |
|---|---|---|---|
| `dark_launch` *(default)* | ON | OFF | New code path dormant in production |
| `kill_switch` | ON | ON | Flag-off reverts to old behaviour |

> **Note:** "dark launch" ≠ "kill switch". Do not confuse them.  
> Creating a flag affects **all** environments simultaneously — it is a production-affecting write requiring human approval.

---

## State machine

```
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

---

## Dev notes by step

| Step | What lands |
|---|---|
| 1 ✅ | Scaffold, config, models, state machine, database, trace helpers, app skeleton |
| 2 | Flagsmith client, GitHub client, verify_credentials script |
| 3 | Heuristics, policy/scoring, LLM client, agent pipeline, executor, full API, tests |
| 4 | React frontend (dark console theme, approval gate UI) |
| 5 | demo-repo, 6-diff eval set, 3-minute demo script |

THIS IS A TESTING LINE
