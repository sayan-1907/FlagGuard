"""
main.py — FastAPI application entry point for FlagGuard.

Routes (§9):
  GET  /api/health                          Shallow or ?deep=true health check
  GET  /api/policy                          Read scoring/gate policy
  PUT  /api/policy                          Update policy (production_lock immutable)
  POST /api/analyze-pr                      Submit PR URL (202 async or ?wait=true)
  GET  /api/proposals                       List proposals (newest first)
  GET  /api/proposals/{id}                  Get single proposal + steps + audit
  GET  /api/proposals/{id}/events           SSE stream of trace events
  POST /api/proposals/{id}/approve          Human approval gate -> execute saga
  POST /api/proposals/{id}/retry            Retry PARTIAL_FAILURE saga
  POST /api/proposals/{id}/compensate       Compensate PARTIAL_FAILURE (soft rollback)
  POST /api/proposals/{id}/reject           Reject proposal (zero mutations)
  POST /api/proposals/{id}/low-risk-comment Post optional comment for SAFE_NO_ACTION
  GET  /api/audit-log                       List audit entries
  POST /api/audit-log/{id}/rollback         Soft or hard rollback
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import agent
import executor
import policy as policy_mod
import trace as trace_mod
import validate as val_mod
from config import Settings, get_settings
from database import close_db, get_db, init_db
from flagsmith_client import FlagsmithClient, FlagsmithError, FlagsmithVersioningError
from github_client import (
    GitHubAllowlistError,
    GitHubClient,
    GitHubError,
    GitHubStaleError,
    GitHubURLError,
    parse_pr_url,
)
from models import (
    AuditAction,
    AuditLogModel,
    InvalidTransitionError,
    PolicyModel,
    ProposalModel,
    ProposalStatus,
    TraceEventModel,
)
from schemas import (
    AnalyzePRRequest,
    AnalyzePRResponse,
    ApproveRequest,
    AuditLogSchema,
    HealthResponse,
    PolicySchema,
    PolicyUpdateRequest,
    ProposalSchema,
    RejectRequest,
    RollbackRequest,
)

# ── Logging setup (no secrets) ────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("flagguard")


# ── Lifecycle ─────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = get_settings()
    logger.info("FlagGuard starting with config: %s", cfg.redacted_dict())
    await init_db()
    logger.info("FlagGuard backend ready on http://%s:%d", cfg.backend_host, cfg.backend_port)
    yield
    await close_db()
    logger.info("FlagGuard backend shut down cleanly.")


# ── FastAPI app ───────────────────────────────────────────────────────────────
app = FastAPI(
    title="FlagGuard",
    description="AI PR Risk Reviewer + Flagsmith Safety Wrapper",
    version="0.2.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# ── CORS (localhost only) ─────────────────────────────────────────────────────
def _cors_origins() -> list[str]:
    try:
        cfg = get_settings()
        vport, bport = cfg.vite_port, cfg.backend_port
    except Exception:
        vport, bport = 5173, 8000
    return [
        f"http://localhost:{vport}",
        f"http://127.0.0.1:{vport}",
        f"http://localhost:{bport}",
        f"http://127.0.0.1:{bport}",
    ]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["*"],
)


# ── Auth dependency ───────────────────────────────────────────────────────────

async def require_admin_token(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> None:
    """
    If FLAGGUARD_ADMIN_TOKEN is configured, enforce it on mutating endpoints.
    GET/HEAD/OPTIONS requests are exempt.
    """
    token = settings.flagguard_admin_token
    if token is None:
        return
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    provided = request.headers.get("X-FlagGuard-Token")
    if not provided or provided != token.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid X-FlagGuard-Token header.",
        )


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/api/health", response_model=HealthResponse, tags=["infra"])
async def health(
    deep: bool = False,
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    """
    Shallow health check (always fast).
    With ?deep=true, live-checks GitHub, Flagsmith (incl. v2 versioning preflight),
    and LLM configuration/connectivity.
    """
    deep_result: dict[str, Any] | None = None
    overall_status = "ok"

    if deep:
        deep_result = {}

        # 1. GitHub live check
        try:
            async with GitHubClient(settings) as gh:
                rl = await gh.verify_token()
                core = rl.get("rate") or rl.get("resources", {}).get("core", {})
                deep_result["github"] = {
                    "ok": True,
                    "rate_remaining": core.get("remaining"),
                    "rate_limit": core.get("limit"),
                }
        except Exception as exc:
            overall_status = "degraded"
            deep_result["github"] = {"ok": False, "error": str(exc)}

        # 2. Flagsmith live check + versioning preflight
        try:
            async with FlagsmithClient(settings) as fs:
                features = await fs.list_features()
                env_infos = await fs.preflight_versioning()
                deep_result["flagsmith"] = {
                    "ok": True,
                    "feature_count": len(features),
                    "environments": [
                        {
                            "name": e.name,
                            "use_v2_feature_versioning": e.use_v2_feature_versioning,
                        }
                        for e in env_infos
                    ],
                }
        except FlagsmithVersioningError as exc:
            overall_status = "degraded"
            deep_result["flagsmith"] = {"ok": False, "versioning_error": str(exc)}
        except Exception as exc:
            overall_status = "degraded"
            deep_result["flagsmith"] = {"ok": False, "error": str(exc)}

        # 3. LLM live check
        try:
            if settings.llm_provider == "gemini":
                import google.genai as genai
                key = settings.gemini_api_key
                if key is None:
                    raise ValueError("GEMINI_API_KEY missing.")
                client = genai.Client(api_key=key.get_secret_value())
                models = list(client.models.list())
                deep_result["llm"] = {
                    "ok": True,
                    "provider": "gemini",
                    "model": settings.llm_model,
                    "accessible_models": len(models),
                }
            else:
                from openai import AsyncOpenAI
                key = settings.openai_api_key
                if key is None:
                    raise ValueError("OPENAI_API_KEY missing.")
                client = AsyncOpenAI(api_key=key.get_secret_value())
                models = await client.models.list()
                deep_result["llm"] = {
                    "ok": True,
                    "provider": "openai",
                    "model": settings.llm_model,
                    "accessible_models": len(list(models.data)),
                }
        except Exception as exc:
            overall_status = "degraded"
            deep_result["llm"] = {"ok": False, "error": str(exc)}

    return HealthResponse(
        status=overall_status,
        version="0.2.0",
        llm_provider=settings.llm_provider,
        llm_model=settings.llm_model,
        flagsmith_project_id=settings.flagsmith_project_id,
        environments=[e.name for e in settings.environments],
        deep=deep_result,
    )


# ── Policy ────────────────────────────────────────────────────────────────────

@app.get("/api/policy", response_model=PolicySchema, tags=["policy"])
async def get_policy(db: AsyncSession = Depends(get_db)) -> PolicySchema:
    """Return the active scoring and gate policy."""
    row = await db.get(PolicyModel, 1)
    if not row:
        raise HTTPException(status_code=404, detail="Policy row not initialised.")
    return PolicySchema.from_orm_model(row)


@app.put(
    "/api/policy",
    response_model=PolicySchema,
    tags=["policy"],
    dependencies=[Depends(require_admin_token)],
)
async def put_policy(
    body: PolicyUpdateRequest,
    db: AsyncSession = Depends(get_db),
) -> PolicySchema:
    """
    Update scoring thresholds or weights.
    Server-side safety: any attempt to set production_lock=false is rejected with 403.
    """
    row = await db.get(PolicyModel, 1)
    if not row:
        raise HTTPException(status_code=404, detail="Policy row not initialised.")

    update_dict = body.model_dump(exclude_none=True)
    try:
        sanitised = policy_mod.validate_policy_update(update_dict, row)
    except policy_mod.PolicyViolationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    for k, v in sanitised.items():
        setattr(row, k, v)
    row.production_lock = True  # belt-and-suspenders
    await db.commit()
    await db.refresh(row)
    return PolicySchema.from_orm_model(row)


# ── Proposals ─────────────────────────────────────────────────────────────────

@app.post(
    "/api/analyze-pr",
    tags=["proposals"],
    status_code=202,
    dependencies=[Depends(require_admin_token)],
)
async def analyze_pr(
    body: AnalyzePRRequest,
    background_tasks: BackgroundTasks,
    wait: bool = False,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """
    Submit a GitHub PR URL for read-only analysis (Lane 1).

    Default: returns 202 {proposal_id, status} and runs in the background.
    With ?wait=true: awaits completion and returns the full ProposalSchema.
    """
    try:
        owner, repo, pr_number = parse_pr_url(body.pr_url)
    except GitHubURLError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    # Enforce repo allowlist before creating any record
    full_repo = f"{owner}/{repo}"
    if settings.allowed_repos and full_repo.lower() not in settings.allowed_repos:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Repository '{full_repo}' is not in GITHUB_ALLOWED_REPOS "
                f"({settings.allowed_repos})."
            ),
        )

    proposal = ProposalModel(
        pr_url=body.pr_url,
        repo_full_name=full_repo,
        pr_number=pr_number,
        head_sha="",
        status=ProposalStatus.ANALYZING,
    )
    db.add(proposal)
    await db.commit()
    await db.refresh(proposal)

    if wait:
        await agent.run_pipeline(proposal.id, body.pr_url, settings)
        await db.refresh(proposal)
        schema = ProposalSchema.from_orm_model(proposal)
        return JSONResponse(schema.model_dump(mode="json"), status_code=200)

    background_tasks.add_task(agent.run_pipeline, proposal.id, body.pr_url, settings)
    resp = AnalyzePRResponse(
        proposal_id=proposal.id,
        status=proposal.status,
        message="Analysis started. Stream progress at /api/proposals/{id}/events.",
    )
    return JSONResponse(resp.model_dump(mode="json"), status_code=202)


@app.get("/api/proposals", response_model=list[ProposalSchema], tags=["proposals"])
async def list_proposals(db: AsyncSession = Depends(get_db)) -> list[ProposalSchema]:
    """List all proposals ordered newest first."""
    stmt = select(ProposalModel).order_by(ProposalModel.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return [ProposalSchema.from_orm_model(r) for r in rows]


@app.get("/api/proposals/{proposal_id}", response_model=ProposalSchema, tags=["proposals"])
async def get_proposal(
    proposal_id: str,
    db: AsyncSession = Depends(get_db),
) -> ProposalSchema:
    """Return full proposal details including risk report, remediation, and steps."""
    row = await db.get(ProposalModel, proposal_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")
    return ProposalSchema.from_orm_model(row)


@app.get("/api/proposals/{proposal_id}/events", tags=["proposals"])
async def proposal_events(
    proposal_id: str,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """
    Server-Sent Events (SSE) stream of trace events for a proposal.
    Replays persisted events from SQLite first, then streams live updates.
    """
    row = await db.get(ProposalModel, proposal_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")

    stmt = (
        select(TraceEventModel)
        .where(TraceEventModel.proposal_id == proposal_id)
        .order_by(TraceEventModel.created_at.asc())
    )
    existing = (await db.execute(stmt)).scalars().all()
    initial = [
        {
            "id": e.id,
            "tool_name": e.tool_name,
            "payload_summary": e.payload_summary,
            "latency_ms": e.latency_ms,
            "status": e.status,
            "error": e.error,
            "created_at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in existing
    ]

    return StreamingResponse(
        trace_mod.stream_events(proposal_id, initial_events=initial),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post(
    "/api/proposals/{proposal_id}/approve",
    response_model=ProposalSchema,
    tags=["proposals"],
    dependencies=[Depends(require_admin_token)],
)
async def approve_proposal(
    proposal_id: str,
    body: ApproveRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProposalSchema:
    """
    Human Approval Gate (Lane 2).

    Validates:
      * Proposal exists and is PENDING_APPROVAL (409 otherwise)
      * proposal_hash matches payload_hash (409 on mismatch)
      * flag_name override (if supplied) matches ^[a-z][a-z0-9_]{2,63}$ (400)
      * enable_in_prod=true requires confirm_production=true (403)
      * PR head SHA matches analysed head_sha (409 + marks STALE if changed)
    """
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")

    if proposal.status != ProposalStatus.PENDING_APPROVAL:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Proposal is in state {proposal.status.value!r}, expected 'PENDING_APPROVAL'.",
        )

    if not proposal.payload_hash or body.proposal_hash != proposal.payload_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="proposal_hash mismatch — the proposal payload has changed or is invalid.",
        )

    if body.flag_name is not None:
        errs = val_mod.validate_flag_name(body.flag_name)
        if errs:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=errs[0])

    # Production lock double-confirmation check
    if body.enable_in_prod and not body.confirm_production:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Production lock is active: enable_in_prod=true requires "
                "confirm_production=true."
            ),
        )

    # Stale PR check before entering EXECUTING
    owner, repo = proposal.repo_full_name.split("/", 1)
    try:
        async with GitHubClient(settings) as gh:
            await gh.assert_head_sha(owner, repo, proposal.pr_number, proposal.head_sha)
    except GitHubStaleError as exc:
        proposal.set_status(ProposalStatus.STALE)
        proposal.error_detail = str(exc)
        db.add(AuditLogModel(
            proposal_id=proposal.id,
            action=AuditAction.STALE,
            pr_url=proposal.pr_url,
            actor="system",
            detail=str(exc),
        ))
        await db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except GitHubError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    # Transition PENDING_APPROVAL -> EXECUTING
    proposal.set_status(ProposalStatus.EXECUTING)
    db.add(AuditLogModel(
        proposal_id=proposal.id,
        action=AuditAction.APPROVED,
        pr_url=proposal.pr_url,
        actor="human",
    ))
    await db.commit()

    # Run saga
    try:
        updated = await executor.execute_proposal(proposal_id, body, db, settings)
    except GitHubStaleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    await db.refresh(updated)
    return ProposalSchema.from_orm_model(updated)


@app.post(
    "/api/proposals/{proposal_id}/retry",
    response_model=ProposalSchema,
    tags=["proposals"],
    dependencies=[Depends(require_admin_token)],
)
async def retry_proposal(
    proposal_id: str,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProposalSchema:
    """Retry a proposal that ended in PARTIAL_FAILURE."""
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")
    if proposal.status != ProposalStatus.PARTIAL_FAILURE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot retry proposal in status {proposal.status.value!r}; expected PARTIAL_FAILURE.",
        )

    try:
        updated = await executor.retry_proposal(proposal_id, db, settings)
    except GitHubStaleError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    await db.refresh(updated)
    return ProposalSchema.from_orm_model(updated)


@app.post(
    "/api/proposals/{proposal_id}/compensate",
    response_model=ProposalSchema,
    tags=["proposals"],
    dependencies=[Depends(require_admin_token)],
)
async def compensate_proposal(
    proposal_id: str,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProposalSchema:
    """Compensate a PARTIAL_FAILURE proposal via soft rollback (disable flag in all envs)."""
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")
    if proposal.status != ProposalStatus.PARTIAL_FAILURE:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot compensate proposal in status {proposal.status.value!r}; expected PARTIAL_FAILURE.",
        )

    updated = await executor.compensate_proposal(proposal_id, db, settings)
    await db.refresh(updated)
    return ProposalSchema.from_orm_model(updated)


@app.post(
    "/api/proposals/{proposal_id}/reject",
    response_model=ProposalSchema,
    tags=["proposals"],
    dependencies=[Depends(require_admin_token)],
)
async def reject_proposal(
    proposal_id: str,
    body: RejectRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> ProposalSchema:
    """Reject a PENDING_APPROVAL proposal. Performs zero external mutations."""
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found.")

    try:
        proposal.set_status(ProposalStatus.REJECTED)
    except InvalidTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    db.add(AuditLogModel(
        proposal_id=proposal.id,
        action=AuditAction.REJECTED,
        pr_url=proposal.pr_url,
        actor="human",
        detail=body.reason if body and body.reason else None,
    ))
    await db.commit()
    await db.refresh(proposal)
    return ProposalSchema.from_orm_model(proposal)


@app.post(
    "/api/proposals/{proposal_id}/low-risk-comment",
    response_model=ProposalSchema,
    tags=["proposals"],
    dependencies=[Depends(require_admin_token)],
)
async def low_risk_comment(
    proposal_id: str,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProposalSchema:
    """Post an optional 'Low risk' summary comment on a SAFE_NO_ACTION PR."""
    try:
        updated = await executor.post_low_risk_comment(proposal_id, db, settings)
    except ValueError as exc:
        msg = str(exc)
        code = 404 if "not found" in msg.lower() else 409
        raise HTTPException(status_code=code, detail=msg)
    await db.refresh(updated)
    return ProposalSchema.from_orm_model(updated)


# ── Audit log ─────────────────────────────────────────────────────────────────

@app.get("/api/audit-log", response_model=list[AuditLogSchema], tags=["audit"])
async def get_audit_log(db: AsyncSession = Depends(get_db)) -> list[AuditLogSchema]:
    """List all audit entries newest first."""
    stmt = select(AuditLogModel).order_by(AuditLogModel.created_at.desc())
    rows = (await db.execute(stmt)).scalars().all()
    return [AuditLogSchema.model_validate(r, from_attributes=True) for r in rows]


@app.post(
    "/api/audit-log/{entry_id}/rollback",
    tags=["audit"],
    dependencies=[Depends(require_admin_token)],
)
async def rollback_audit(
    entry_id: str,
    body: RollbackRequest,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """
    Roll back an executed flag deployment.
      * mode='soft': disable the Flagsmith flag in all environments + PR notice.
      * mode='hard': DELETE the Flagsmith feature (requires confirm_hard=true).
    """
    try:
        result = await executor.rollback_proposal(
            entry_id,
            mode=body.mode,
            confirm_hard=body.confirm_hard,
            db=db,
            settings=settings,
        )
    except ValueError as exc:
        msg = str(exc)
        code = 404 if "not found" in msg.lower() else 400
        raise HTTPException(status_code=code, detail=msg)
    except InvalidTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except FlagsmithError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))

    return JSONResponse({"status": "rolled_back", **result})


# ── Dev entrypoint ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    cfg = get_settings()
    uvicorn.run(
        "main:app",
        host=cfg.backend_host,
        port=cfg.backend_port,
        reload=True,
        log_level="info",
    )
