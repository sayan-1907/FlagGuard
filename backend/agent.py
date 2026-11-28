"""
agent.py — Pipeline orchestrator (Lane 1: autonomous, read-only).

Runs all analysis steps in sequence, emitting trace events at each step.
Never touches Flagsmith or GitHub writes — that is the executor's job.

Pipeline:
  1. fetch_pr            → PRInfo (persists head_sha, repo_full_name, pr_number)
  2. fetch_files         → list[PRFile]
  3. fetch_contents      → dict[filename, content]
  4. triage              → TriageResult (deterministic)
  5. extract_signals     → SignalResponse (LLM, read-only)
  6. score               → int, RiskTier (deterministic)
  7. fast_path?          → SAFE_NO_ACTION if score < min_score
  8. list_flagsmith      → list[FlagsmithFeature] (read-only)
  9. draft_remediation   → RemediationResponse (LLM, read-only)
  10. validate           → ValidationResult (deterministic, retries LLM once)
  11. conflict_check     → ConflictCheckResult (case-insensitive)
  12. persist            → ProposalModel persisted as PENDING_APPROVAL
"""

from __future__ import annotations

import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

import heuristics
import policy
import validate as val
from config import Settings
from database import get_session_factory
from flagsmith_client import FlagsmithClient
from github_client import GitHubClient, PRFile
from llm_client import LLMClient
from models import PolicyModel, ProposalModel, ProposalStatus, RiskTier, RolloutMode
from policy import ConflictCheckResult, Signal
from schemas import RemediationSchema, RiskReportSchema, SignalSchema
from templates.loader import sdk_already_present
from trace import emit, timed_step

logger = logging.getLogger(__name__)

# Budget for combined diff sent to LLM (~15k tokens)
_MAX_DIFF_CHARS = 60_000


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

async def run_pipeline(
    proposal_id: str,
    pr_url: str,
    settings: Settings,
) -> None:
    """
    Run the full analysis pipeline for a PR.

    This function manages its own DB session so it can run as a FastAPI
    background task (after the request session has closed).

    On completion it updates the proposal status to:
      PENDING_APPROVAL  — risky, requires human action
      SAFE_NO_ACTION    — low risk, no flag needed
      FAILED_ANALYSIS   — an unrecoverable error occurred
    """
    factory = get_session_factory()
    async with factory() as db:
        await _run(proposal_id, pr_url, settings, db)


async def _run(
    proposal_id: str,
    pr_url: str,
    settings: Settings,
    db: AsyncSession,
) -> None:
    """Inner pipeline — runs inside an existing DB session."""

    async def _fail(msg: str) -> None:
        """Mark the proposal as FAILED_ANALYSIS and persist."""
        try:
            proposal = await db.get(ProposalModel, proposal_id)
            if proposal and proposal.status == ProposalStatus.ANALYZING:
                proposal.set_status(ProposalStatus.FAILED_ANALYSIS)
                proposal.error_detail = msg[:2000]
                await db.commit()
            await emit(
                db,
                proposal_id=proposal_id,
                tool_name="pipeline_failed",
                payload_summary=msg[:300],
                status="error",
                error=msg[:500],
            )
            await db.commit()
        except Exception as db_exc:
            logger.error("Could not persist failure: %s", db_exc)
        logger.error("Pipeline FAILED for proposal %s: %s", proposal_id, msg)

    # ── 1. Fetch PR ───────────────────────────────────────────────────────────
    pr_info = None
    pr_files: list[PRFile] = []
    file_contents: dict[str, str] = {}
    truncated_files: list[str] = []

    try:
        async with GitHubClient(settings) as gh:
            async with timed_step(db, proposal_id=proposal_id, tool_name="fetch_pr") as ctx:
                pr_info = await gh.fetch_pr(pr_url)
                ctx["payload_summary"] = (
                    f"PR #{pr_info.number} '{pr_info.title}' by @{pr_info.author} "
                    f"head={pr_info.head_sha[:8]}"
                )

            # Persist head_sha and repo metadata immediately
            proposal = await db.get(ProposalModel, proposal_id)
            if proposal:
                proposal.head_sha = pr_info.head_sha
                proposal.repo_full_name = pr_info.base_repo
                proposal.pr_number = pr_info.number
                await db.commit()

            owner, repo = pr_info.base_repo.split("/", 1)

            # ── 2. Fetch files ────────────────────────────────────────────────
            async with timed_step(db, proposal_id=proposal_id, tool_name="fetch_files") as ctx:
                pr_files = await gh.fetch_pr_files(owner, repo, pr_info.number)
                ctx["payload_summary"] = f"{len(pr_files)} file(s) after filtering"

            # ── 3. Fetch file contents at head SHA ────────────────────────────
            async with timed_step(db, proposal_id=proposal_id, tool_name="fetch_contents") as ctx:
                for pf in pr_files:
                    fc = await gh.fetch_file_content(owner, repo, pf.filename, pr_info.head_sha)
                    if fc:
                        file_contents[pf.filename] = fc.content
                    else:
                        truncated_files.append(pf.filename)
                ctx["payload_summary"] = (
                    f"fetched {len(file_contents)} file content(s); "
                    f"{len(truncated_files)} truncated/binary"
                )

    except Exception as exc:
        await _fail(f"GitHub fetch error: {exc}")
        return

    if pr_info is None:
        await _fail("PR fetch returned no data.")
        return

    # ── 4. Triage (deterministic) ─────────────────────────────────────────────
    try:
        async with timed_step(db, proposal_id=proposal_id, tool_name="triage") as ctx:
            triage_result = heuristics.triage(pr_files)
            summary = heuristics.summarise_triage(triage_result)
            ctx["payload_summary"] = summary
    except Exception as exc:
        await _fail(f"Triage error: {exc}")
        return

    # Fast-path: no candidates at all → SAFE_NO_ACTION
    if not triage_result.has_candidates:
        await _persist_safe(db, proposal_id, pr_info, truncated_files)
        return

    # Build the combined diff text from candidates, respecting token/char budget
    diff_parts: list[str] = []
    diff_chars = 0
    for c in triage_result.candidates:
        chunk = f"=== {c.file} (lines {c.line_start}–{c.line_end}) ===\n{c.patch}"
        if diff_chars + len(chunk) > _MAX_DIFF_CHARS:
            if c.file not in truncated_files:
                truncated_files.append(c.file)
            continue
        diff_parts.append(chunk)
        diff_chars += len(chunk)
    combined_diff = "\n\n".join(diff_parts)

    # ── 5. Signal extraction (LLM) ────────────────────────────────────────────
    llm = LLMClient(settings)
    signal_response = None
    try:
        async with timed_step(db, proposal_id=proposal_id, tool_name="extract_signals") as ctx:
            signal_response = await llm.extract_signals(
                diff_text=combined_diff,
                file_contents=file_contents,
                candidate_summary=heuristics.summarise_triage(triage_result),
            )
            ctx["payload_summary"] = (
                f"{len(signal_response.signals)} signal(s) extracted"
            )
    except Exception as exc:
        await _fail(f"LLM signal extraction error: {exc}")
        return

    if not signal_response or not signal_response.signals:
        await _persist_safe(db, proposal_id, pr_info, truncated_files)
        return

    # ── 6. Score (deterministic) ──────────────────────────────────────────────
    policy_row = await db.get(PolicyModel, 1)
    weights = json.loads(policy_row.category_weights) if policy_row else settings.category_weights
    min_score = policy_row.min_score if policy_row else settings.policy_min_score
    low_thr = policy_row.low_threshold if policy_row else settings.policy_low_threshold
    high_thr = policy_row.high_threshold if policy_row else settings.policy_high_threshold

    signals_for_scoring: list[Signal] = [
        Signal(
            file=s.file,
            line_start=s.line_start,
            line_end=s.line_end,
            category=s.category,
            severity=s.severity,
            confidence=s.confidence,
            evidence=s.evidence,
        )
        for s in signal_response.signals
    ]

    async with timed_step(db, proposal_id=proposal_id, tool_name="score") as ctx:
        score = policy.compute_score(signals_for_scoring, weights)
        tier = policy.get_tier(score, low_thr, high_thr)
        needs_flag = policy.requires_flag(score, min_score)
        ctx["payload_summary"] = f"score={score}, tier={tier.value}, requires_flag={needs_flag}"

    # Build the risk report
    report = RiskReportSchema(
        signals=[
            SignalSchema(
                file=s.file,
                line_start=s.line_start,
                line_end=s.line_end,
                category=s.category,
                severity=s.severity,
                confidence=s.confidence,
                evidence=s.evidence,
            )
            for s in signal_response.signals
        ],
        reasoning=signal_response.reasoning,
        score=score,
        tier=tier,
        requires_flag=needs_flag,
        truncated_files=truncated_files,
        pr_title=pr_info.title,
        pr_author=pr_info.author,
        pr_url=pr_url,
        total_files_examined=triage_result.total_files_examined,
        skipped_files=len(triage_result.skipped_files),
    )

    # Fast-path: low risk → SAFE_NO_ACTION
    if not needs_flag:
        await _persist_safe(db, proposal_id, pr_info, truncated_files, report=report)
        return

    # ── 7. List existing Flagsmith features (read-only) ───────────────────────
    existing_features: list = []
    try:
        async with FlagsmithClient(settings) as fs:
            async with timed_step(db, proposal_id=proposal_id, tool_name="list_flagsmith_features") as ctx:
                existing_features = await fs.list_features()
                ctx["payload_summary"] = f"{len(existing_features)} existing flag(s) fetched"
    except Exception as exc:
        logger.warning("Flagsmith feature listing failed: %s — continuing without it.", exc)
        existing_features = []

    # ── 8. Draft remediation (LLM) ────────────────────────────────────────────
    remediation_resp = None
    try:
        async with timed_step(db, proposal_id=proposal_id, tool_name="draft_remediation") as ctx:
            remediation_resp = await llm.draft_remediation(
                signals=signal_response.signals,
                file_contents=file_contents,
                existing_flag_names=[f.name for f in existing_features],
            )
            ctx["payload_summary"] = (
                f"flag='{remediation_resp.flag_name}', "
                f"file='{remediation_resp.target_file}', "
                f"mode='{remediation_resp.rollout_mode}'"
            )
    except Exception as exc:
        logger.warning("Remediation draft failed: %s — degrading to report-only.", exc)
        await _persist_pending(
            db, proposal_id, pr_info, score, tier, report, remediation=None
        )
        return

    # ── 9. Validate (deterministic, retry once) ───────────────────────────────
    target_content = file_contents.get(remediation_resp.target_file, "")
    existing_flag_names_lower = [f.name.lower() for f in existing_features]

    async with timed_step(db, proposal_id=proposal_id, tool_name="validate_remediation") as ctx:
        v_result = val.validate_remediation(
            flag_name=remediation_resp.flag_name,
            original_code=remediation_resp.original_code,
            wrapped_code=remediation_resp.wrapped_code,
            language=remediation_resp.language,
            target_file=remediation_resp.target_file,
            file_content=target_content,
            existing_flag_names=existing_flag_names_lower,
        )

        if not v_result.valid:
            # Retry LLM once with validation errors
            retry_msg = val.build_retry_prompt(v_result)
            ctx["payload_summary"] = f"validation FAILED ({len(v_result.errors)} error(s)) — retrying"
            try:
                remediation_resp = await llm.draft_remediation(
                    signals=signal_response.signals,
                    file_contents=file_contents,
                    existing_flag_names=[f.name for f in existing_features],
                    retry_prompt=retry_msg,
                )
                target_content = file_contents.get(remediation_resp.target_file, "")
                v_result = val.validate_remediation(
                    flag_name=remediation_resp.flag_name,
                    original_code=remediation_resp.original_code,
                    wrapped_code=remediation_resp.wrapped_code,
                    language=remediation_resp.language,
                    target_file=remediation_resp.target_file,
                    file_content=target_content,
                    existing_flag_names=existing_flag_names_lower,
                )
            except Exception as exc:
                logger.warning("LLM retry failed: %s — degrading to report-only.", exc)
                await _persist_pending(
                    db, proposal_id, pr_info, score, tier, report, remediation=None
                )
                return

        # If syntax/verbatim/format still fails after retry, degrade to report-only.
        # (If the *only* failure is flag-name collision, conflict_check handles it in the gate.)
        non_collision_errors = [
            e for e in v_result.errors if "already exists in Flagsmith" not in e
        ]
        if non_collision_errors:
            logger.warning(
                "Validation failed after retry — degrading to report-only. Errors: %s",
                v_result.errors,
            )
            await _persist_pending(
                db, proposal_id, pr_info, score, tier, report, remediation=None
            )
            return

        ctx["payload_summary"] = (
            f"validation OK; {len(v_result.warnings)} warning(s)"
        )

    # ── 10. Conflict check on final flag name ─────────────────────────────────
    async with timed_step(db, proposal_id=proposal_id, tool_name="conflict_check") as ctx:
        conflict: ConflictCheckResult = policy.check_flag_name_conflict(
            remediation_resp.flag_name,
            [f.name for f in existing_features],
            {f.name.lower(): f.id for f in existing_features},
        )
        if conflict.has_collision:
            ctx["payload_summary"] = (
                f"collision on '{conflict.proposed_name}' → "
                f"suggested='{conflict.suggested_name}', reuse={conflict.reuse_existing}"
            )
        else:
            ctx["payload_summary"] = f"no collision for '{conflict.proposed_name}'"

    # ── SDK missing warning ───────────────────────────────────────────────────
    sdk_warning: str | None = None
    if not sdk_already_present(target_content, remediation_resp.language, remediation_resp.framework):
        sdk_warning = (
            f"The Flagsmith SDK does not appear to be imported in '{remediation_resp.target_file}'. "
            "Add the appropriate SDK dependency and initialise it before using the flag check."
        )
    report.sdk_missing_warning = sdk_warning

    # Build final remediation schema
    remediation_schema = RemediationSchema(
        target_file=remediation_resp.target_file,
        start_line=remediation_resp.start_line,
        end_line=remediation_resp.end_line,
        original_code=remediation_resp.original_code,
        wrapped_code=remediation_resp.wrapped_code,
        language=remediation_resp.language,
        framework=remediation_resp.framework,
        flag_name=remediation_resp.flag_name,
        flag_description=remediation_resp.flag_description,
        rollout_mode=RolloutMode(remediation_resp.rollout_mode),
        imports_needed=remediation_resp.imports_needed,
        conflict_has_collision=conflict.has_collision,
        conflict_suggested_name=conflict.suggested_name,
        conflict_reuse_existing=conflict.reuse_existing,
        validation_warnings=v_result.warnings,
    )

    # ── 11. Persist PENDING_APPROVAL ─────────────────────────────────────────
    await _persist_pending(
        db, proposal_id, pr_info, score, tier, report, remediation=remediation_schema
    )


# ─────────────────────────────────────────────────────────────────────────────
# Persistence helpers
# ─────────────────────────────────────────────────────────────────────────────

async def _persist_safe(
    db: AsyncSession,
    proposal_id: str,
    pr_info,
    truncated_files: list[str],
    report: RiskReportSchema | None = None,
) -> None:
    """Mark proposal as SAFE_NO_ACTION."""
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        return
    if report is None:
        report = RiskReportSchema(
            signals=[],
            reasoning=["No risky hunks detected by heuristics or LLM."],
            score=0,
            tier=RiskTier.LOW,
            requires_flag=False,
            truncated_files=truncated_files,
            pr_title=pr_info.title,
            pr_author=pr_info.author,
            pr_url=proposal.pr_url,
        )
    proposal.set_status(ProposalStatus.SAFE_NO_ACTION)
    proposal.risk_score = report.score
    proposal.risk_tier = report.tier
    proposal.requires_flag = False
    proposal.report = json.dumps(report.model_dump(mode="json"))
    await db.commit()
    await emit(
        db,
        proposal_id=proposal_id,
        tool_name="pipeline_complete",
        payload_summary="SAFE_NO_ACTION — no flag required.",
        status="ok",
    )
    await db.commit()
    logger.info("Proposal %s → SAFE_NO_ACTION", proposal_id)


async def _persist_pending(
    db: AsyncSession,
    proposal_id: str,
    pr_info,
    score: int,
    tier: RiskTier,
    report: RiskReportSchema,
    remediation: RemediationSchema | None,
) -> None:
    """Persist the analysis result and transition to PENDING_APPROVAL."""
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        return
    proposal.set_status(ProposalStatus.PENDING_APPROVAL)
    proposal.risk_score = score
    proposal.risk_tier = tier
    proposal.requires_flag = True
    proposal.report = json.dumps(report.model_dump(mode="json"))
    if remediation:
        proposal.remediation = json.dumps(remediation.model_dump(mode="json"))
    # Compute payload hash AFTER all fields are set
    proposal.payload_hash = proposal.compute_payload_hash()
    await db.commit()
    await emit(
        db,
        proposal_id=proposal_id,
        tool_name="pipeline_complete",
        payload_summary=(
            f"PENDING_APPROVAL — score={score}, tier={tier.value}, "
            f"flag={'yes' if remediation else 'report-only'}"
        ),
        status="ok",
    )
    await db.commit()
    logger.info("Proposal %s → PENDING_APPROVAL (score=%d, tier=%s)", proposal_id, score, tier.value)
