"""
executor.py — Saga executor for Flagsmith + GitHub writes.

This is the ONLY place that mutates Flagsmith or GitHub.
It runs ONLY after human approval at the gate.

Saga steps (executed in order; each is idempotent):
  1. create_flag       — POST /projects/{pid}/features/
  2. patch_env_states  — PATCH /environments/{key}/featurestates/{id}/ per env
  3. post_github       — POST /pulls/{n}/reviews + POST /issues/{n}/comments

On failure of any saga step → PARTIAL_FAILURE (retry or compensate available).

Rollback:
  soft: PATCH all envs to disabled (saves previous states).
  hard: DELETE feature from Flagsmith + append "rolled back" notice to PR comment.
        Requires confirm_hard=True.

Idempotency:
  * create_flag: if proposal.flagsmith_feature_id is already set, skip creation.
  * post_github: if proposal.github_review_id / github_comment_id is already set, skip posting.
"""

from __future__ import annotations

import difflib
import json
import logging
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

import heuristics
from config import Settings
from flagsmith_client import FlagsmithClient, FlagsmithError
from github_client import GitHubClient, GitHubReviewComment, PRFile
from models import (
    AuditAction,
    AuditLogModel,
    ExecutionStepModel,
    ExecutionStepStatus,
    ProposalModel,
    ProposalStatus,
)
from schemas import ApproveRequest, RemediationSchema
from trace import emit

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


async def _new_step(
    db: AsyncSession,
    proposal_id: str,
    name: str,
    attempt: int = 1,
) -> ExecutionStepModel:
    step = ExecutionStepModel(
        proposal_id=proposal_id,
        step_name=name,
        status=ExecutionStepStatus.PENDING,
        attempt=attempt,
    )
    db.add(step)
    await db.flush()   # get generated id
    return step


async def _emit_step(
    db: AsyncSession,
    proposal_id: str,
    step_name: str,
    summary: str,
    status: str = "ok",
    error: str | None = None,
) -> None:
    await emit(
        db,
        proposal_id=proposal_id,
        tool_name=step_name,
        payload_summary=summary,
        status=status,
        error=error,
    )
    await db.commit()


def _mark_partial_failure(proposal: ProposalModel) -> None:
    """Safely move proposal into PARTIAL_FAILURE (or keep it there on retry)."""
    if proposal.status != ProposalStatus.PARTIAL_FAILURE:
        proposal.set_status(ProposalStatus.PARTIAL_FAILURE)


# ─────────────────────────────────────────────────────────────────────────────
# Comment & diff body builders
# ─────────────────────────────────────────────────────────────────────────────

def _build_fenced_diff(remediation: RemediationSchema) -> str:
    """Build a unified-style fenced diff block as fallback when inline suggestion cannot anchor."""
    orig_lines = remediation.original_code.splitlines()
    wrap_lines = remediation.wrapped_code.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            orig_lines,
            wrap_lines,
            fromfile=f"a/{remediation.target_file}",
            tofile=f"b/{remediation.target_file}",
            lineterm="",
        )
    )
    if not diff_lines:
        diff_text = "\n".join(f"- {l}" for l in orig_lines) + "\n" + "\n".join(
            f"+ {l}" for l in wrap_lines
        )
    else:
        diff_text = "\n".join(diff_lines)
    return f"```diff\n{diff_text}\n```"


def _build_summary_comment(
    proposal: ProposalModel,
    remediation: RemediationSchema | None,
    enable_in_dev: bool,
    enable_in_prod: bool,
    rollout_mode: str,
    fallback_diff: bool = False,
) -> str:
    """Build the markdown summary comment posted on the PR."""
    report = proposal.report_dict()
    score = report.get("score", 0) if report else 0
    tier = report.get("tier", "UNKNOWN") if report else "UNKNOWN"
    tier_emoji = {"HIGH": "🔴", "MEDIUM": "🟡", "LOW": "🟢"}.get(tier, "⚪")

    lines = [
        "## 🚦 FlagGuard Risk Analysis",
        "",
        f"**Risk Score:** {score}/100 &nbsp; {tier_emoji} **{tier}**",
        "",
    ]

    if report and report.get("signals"):
        lines.append("### Detected Signals")
        for sig in report["signals"]:
            lines.append(
                f"- `{sig['category']}` severity={sig['severity']}/5 "
                f"confidence={sig['confidence']:.0%} — {sig['file']}:{sig['line_start']}–{sig['line_end']}"
            )
            lines.append(f"  > {sig['evidence']}")
        lines.append("")

    if remediation:
        effective_flag = proposal.flagsmith_feature_name or remediation.flag_name
        mode_label = (
            "🌑 Dark Launch (Dev ON, Prod OFF)"
            if rollout_mode == "dark_launch"
            else "🔴 Kill Switch (flag-off reverts to old behaviour)"
        )
        lines += [
            f"### Flagsmith Flag: `{effective_flag}`",
            f"**Rollout Mode:** {mode_label}",
            "",
            "| Environment | Enabled |",
            "|---|---|",
            f"| Development | {'✅' if enable_in_dev else '❌'} |",
            f"| Production | {'✅' if enable_in_prod else '❌'} |",
            "",
            f"**Flag Description:** {remediation.flag_description}",
            "",
        ]
        if fallback_diff:
            lines += [
                "### Suggested Flag Wrap (Fenced Diff)",
                "> Target lines span outside the RIGHT-side diff hunks, so this suggestion is provided as a patch below:",
                "",
                _build_fenced_diff(remediation),
                "",
            ]
        if report and report.get("sdk_missing_warning"):
            lines.append(f"> ⚠️ **{report['sdk_missing_warning']}**")
            lines.append("")

    if report and report.get("truncated_files"):
        lines.append(
            f"> ℹ️ **Note:** {len(report['truncated_files'])} file(s) were too large "
            "or outside the token budget and were skipped."
        )
        lines.append("")

    lines.append(
        "_Generated by FlagGuard — AI PR Risk Reviewer + Flagsmith Safety Wrapper_"
    )
    return "\n".join(lines)


def _build_suggestion_body(remediation: RemediationSchema, effective_flag_name: str) -> str:
    """Build the inline suggestion block for a GitHub review comment."""
    return (
        f"**FlagGuard suggestion:** wrap this code in a `{effective_flag_name}` feature flag.\n\n"
        f"```suggestion\n{remediation.wrapped_code}\n```"
    )


def _can_anchor_suggestion(
    pr_files: list[PRFile],
    target_file: str,
    start_line: int,
    end_line: int,
) -> bool:
    """
    Parse patch hunks for `target_file` and verify that EVERY line in
    [start_line, end_line] is a RIGHT-side line in the diff.
    If not (or if patch is unavailable), return False so caller falls back to
    a fenced diff in the summary comment.
    """
    if start_line < 1 or end_line < start_line:
        return False

    matching = next((f for f in pr_files if f.filename == target_file), None)
    if not matching or not matching.patch:
        return False

    right_lines = heuristics.extract_right_side_lines(matching.patch)
    if not right_lines:
        return False

    return all(line in right_lines for line in range(start_line, end_line + 1))


# ─────────────────────────────────────────────────────────────────────────────
# Main saga
# ─────────────────────────────────────────────────────────────────────────────

async def execute_proposal(
    proposal_id: str,
    approve_params: ApproveRequest,
    db: AsyncSession,
    settings: Settings,
    attempt: int = 1,
) -> ProposalModel:
    """
    Execute the approval saga for a proposal.

    Returns the updated ProposalModel.
    Raises GitHubStaleError (409) if the PR head SHA has changed.
    """
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise ValueError(f"Proposal {proposal_id} not found.")

    remediation_data = proposal.remediation_dict()
    remediation: RemediationSchema | None = (
        RemediationSchema(**remediation_data) if remediation_data else None
    )

    # Determine effective flag name (approval override wins)
    flag_name = (
        approve_params.flag_name
        or proposal.flagsmith_feature_name
        or (remediation.flag_name if remediation else None)
        or f"flagguard_flag_{proposal_id[:8]}"
    )

    rollout_mode = (
        (approve_params.rollout_mode.value if approve_params.rollout_mode else None)
        or (remediation.rollout_mode.value if remediation else "dark_launch")
    )
    enable_in_dev = approve_params.enable_in_dev
    enable_in_prod = approve_params.enable_in_prod

    owner, repo = proposal.repo_full_name.split("/", 1)

    # ── Pre-flight: stale check ───────────────────────────────────────────────
    async with GitHubClient(settings) as gh:
        await gh.assert_head_sha(owner, repo, proposal.pr_number, proposal.head_sha)

    feature_id: int | None = proposal.flagsmith_feature_id  # idempotency
    feature_name: str | None = proposal.flagsmith_feature_name
    env_results: dict[str, bool] = {}
    prev_states: dict[str, bool] = {}
    feature_state_ids: list[int] = []

    # ── Step 1 & 2: Flagsmith create + env patch ──────────────────────────────
    if approve_params.action_mode in ("full", "flag_only"):
        step1 = await _new_step(db, proposal_id, "create_flag", attempt=attempt)
        await db.commit()
        try:
            if feature_id is None:  # not yet created
                async with FlagsmithClient(settings) as fs:
                    feature = await fs.create_feature(
                        name=flag_name,
                        description=(
                            remediation.flag_description if remediation
                            else f"FlagGuard auto-created flag for PR #{proposal.pr_number}"
                        ),
                        default_enabled=False,
                    )
                    feature_id = feature.id
                    feature_name = feature.name
                    proposal.flagsmith_feature_id = feature_id
                    proposal.flagsmith_feature_name = feature_name
                    step1.finish(success=True, result={"feature_id": feature_id, "name": feature_name})
                    await _emit_step(
                        db, proposal_id, "create_flag",
                        f"Created flag '{feature_name}' (id={feature_id})",
                    )
            else:
                step1.finish(success=True, result={"feature_id": feature_id, "idempotent": True})
                await _emit_step(
                    db, proposal_id, "create_flag",
                    f"Flag already exists (id={feature_id}) — skipped.",
                )

        except FlagsmithError as exc:
            step1.finish(success=False, error=str(exc))
            _mark_partial_failure(proposal)
            proposal.error_detail = str(exc)[:2000]
            await db.commit()
            await _emit_step(
                db, proposal_id, "create_flag",
                f"Failed to create flag: {exc}",
                status="error",
                error=str(exc),
            )
            return proposal

        # ── Step 2: Patch env states ──────────────────────────────────────────
        step2 = await _new_step(db, proposal_id, "patch_env_states", attempt=attempt)
        await db.commit()
        try:
            async with FlagsmithClient(settings) as fs:
                for env in settings.environments:
                    desired = enable_in_prod if "prod" in env.name.lower() else enable_in_dev

                    states = await fs.list_feature_states(
                        env_key=env.key, feature_id=feature_id
                    )
                    if states:
                        prev_states[env.name] = states[0].enabled
                        feature_state_ids.append(states[0].id)

                    patched = await fs.set_feature_enabled_in_env(
                        env_key=env.key,
                        env_name=env.name,
                        feature_id=feature_id,
                        enabled=desired,
                    )
                    env_results[env.name] = patched.enabled
                    logger.info("Set '%s' in '%s' → %s", feature_name, env.name, patched.enabled)

            step2.finish(success=True, result=env_results)
            await _emit_step(
                db, proposal_id, "patch_env_states",
                f"Env states: {env_results}",
            )
        except FlagsmithError as exc:
            step2.finish(success=False, error=str(exc))
            _mark_partial_failure(proposal)
            proposal.error_detail = str(exc)[:2000]
            db.add(AuditLogModel(
                proposal_id=proposal_id,
                action=AuditAction.PARTIAL_FAILURE,
                pr_url=proposal.pr_url,
                actor="human",
                flagsmith_feature_id=proposal.flagsmith_feature_id,
                flagsmith_feature_name=proposal.flagsmith_feature_name,
                detail=json.dumps({"failed_step": "patch_env_states", "error": str(exc)}),
            ))
            await db.commit()
            await _emit_step(
                db, proposal_id, "patch_env_states",
                f"Failed to patch env states: {exc}",
                status="error",
                error=str(exc),
            )
            return proposal

    # ── Step 3: Post GitHub review + summary comment ──────────────────────────
    if approve_params.action_mode in ("full", "review_only"):
        step3 = await _new_step(db, proposal_id, "post_github", attempt=attempt)
        await db.commit()
        try:
            async with GitHubClient(settings) as gh:
                comments: list[GitHubReviewComment] = []
                fallback_diff = False

                if remediation and approve_params.action_mode == "full":
                    pr_files = await gh.fetch_pr_files(owner, repo, proposal.pr_number)
                    if _can_anchor_suggestion(
                        pr_files,
                        remediation.target_file,
                        remediation.start_line,
                        remediation.end_line,
                    ):
                        comments.append(
                            GitHubReviewComment(
                                path=remediation.target_file,
                                line=remediation.end_line,
                                start_line=(
                                    remediation.start_line
                                    if remediation.start_line < remediation.end_line
                                    else None
                                ),
                                side="RIGHT",
                                start_side=(
                                    "RIGHT"
                                    if remediation.start_line < remediation.end_line
                                    else None
                                ),
                                body=_build_suggestion_body(remediation, flag_name),
                            )
                        )
                    else:
                        fallback_diff = True

                summary_body = _build_summary_comment(
                    proposal,
                    remediation,
                    enable_in_dev,
                    enable_in_prod,
                    rollout_mode,
                    fallback_diff=fallback_diff,
                )

                if proposal.github_review_id is None:
                    review_body = (
                        "## FlagGuard Risk Review\n\nSee the summary comment below for details.\n"
                        if comments else summary_body
                    )
                    review = await gh.post_review(
                        owner, repo, proposal.pr_number,
                        commit_id=proposal.head_sha,
                        body=review_body,
                        comments=comments,
                    )
                    proposal.github_review_id = review.id
                    proposal.github_review_url = review.html_url

                if proposal.github_comment_id is None:
                    comment = await gh.post_issue_comment(
                        owner, repo, proposal.pr_number, body=summary_body
                    )
                    proposal.github_comment_id = comment.id
                    proposal.github_comment_url = comment.html_url

            step3.finish(
                success=True,
                result={
                    "review_id": proposal.github_review_id,
                    "review_url": proposal.github_review_url,
                    "comment_id": proposal.github_comment_id,
                    "comment_url": proposal.github_comment_url,
                    "fallback_diff": fallback_diff,
                },
            )
            await _emit_step(
                db, proposal_id, "post_github",
                f"Review posted: {proposal.github_review_url}",
            )

        except Exception as exc:
            step3.finish(success=False, error=str(exc))
            _mark_partial_failure(proposal)
            proposal.error_detail = str(exc)[:2000]
            db.add(AuditLogModel(
                proposal_id=proposal_id,
                action=AuditAction.PARTIAL_FAILURE,
                pr_url=proposal.pr_url,
                actor="human",
                flagsmith_feature_id=proposal.flagsmith_feature_id,
                flagsmith_feature_name=proposal.flagsmith_feature_name,
                flagsmith_feature_state_ids=json.dumps(feature_state_ids) if feature_state_ids else None,
                previous_env_states=json.dumps(prev_states) if prev_states else None,
                current_env_states=json.dumps(env_results) if env_results else None,
                detail=json.dumps({"failed_step": "post_github", "error": str(exc)}),
            ))
            await db.commit()
            await _emit_step(
                db, proposal_id, "post_github",
                f"GitHub review post failed: {exc}",
                status="error",
                error=str(exc),
            )
            return proposal

    # ── All steps succeeded ───────────────────────────────────────────────────
    proposal.set_status(ProposalStatus.EXECUTED)
    proposal.error_detail = None

    audit = AuditLogModel(
        proposal_id=proposal_id,
        action=AuditAction.EXECUTED,
        pr_url=proposal.pr_url,
        actor="human",
        flagsmith_feature_id=proposal.flagsmith_feature_id,
        flagsmith_feature_name=proposal.flagsmith_feature_name,
        flagsmith_feature_state_ids=json.dumps(feature_state_ids) if feature_state_ids else None,
        previous_env_states=json.dumps(prev_states) if prev_states else None,
        current_env_states=json.dumps(env_results) if env_results else None,
        github_review_id=proposal.github_review_id,
        github_comment_id=proposal.github_comment_id,
        github_review_url=proposal.github_review_url,
        github_comment_url=proposal.github_comment_url,
        detail=json.dumps({
            "rollout_mode": rollout_mode,
            "action_mode": approve_params.action_mode,
        }),
    )
    db.add(audit)
    await db.commit()
    await _emit_step(db, proposal_id, "saga_complete", "All saga steps completed successfully.")
    return proposal


# ─────────────────────────────────────────────────────────────────────────────
# Retry & Compensate (for PARTIAL_FAILURE)
# ─────────────────────────────────────────────────────────────────────────────

async def retry_proposal(
    proposal_id: str,
    db: AsyncSession,
    settings: Settings,
) -> ProposalModel:
    """
    Retry a proposal stuck in PARTIAL_FAILURE.
    Re-uses idempotency markers (flagsmith_feature_id, github_review_id, etc.)
    so completed steps are skipped and failed steps are retried.
    """
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise ValueError(f"Proposal {proposal_id} not found.")
    if proposal.status != ProposalStatus.PARTIAL_FAILURE:
        raise ValueError(
            f"Proposal {proposal_id} is in status {proposal.status.value!r}; "
            "retry is only valid for PARTIAL_FAILURE."
        )

    attempt = len(proposal.execution_steps) + 1
    remediation_data = proposal.remediation_dict()
    rollout = (remediation_data or {}).get("rollout_mode", "dark_launch")

    # Recover approval intent from last AuditLogModel if present
    action_mode = "full"
    enable_in_dev = True
    enable_in_prod = rollout == "kill_switch"
    for a in reversed(proposal.audit_entries):
        if a.current_env_states:
            try:
                states = json.loads(a.current_env_states)
                for k, v in states.items():
                    if "prod" in k.lower():
                        enable_in_prod = bool(v)
                    else:
                        enable_in_dev = bool(v)
            except Exception:
                pass
        if a.detail:
            try:
                d = json.loads(a.detail)
                action_mode = d.get("action_mode", action_mode)
                rollout = d.get("rollout_mode", rollout)
            except Exception:
                pass
        break

    from models import RolloutMode as RM
    retry_req = ApproveRequest(
        proposal_hash=proposal.payload_hash or "",
        flag_name=proposal.flagsmith_feature_name,
        enable_in_dev=enable_in_dev,
        enable_in_prod=enable_in_prod,
        confirm_production=enable_in_prod,
        rollout_mode=RM(rollout),
        action_mode=action_mode,  # type: ignore[arg-type]
    )

    db.add(AuditLogModel(
        proposal_id=proposal_id,
        action=AuditAction.RETRY,
        pr_url=proposal.pr_url,
        actor="human",
        flagsmith_feature_id=proposal.flagsmith_feature_id,
        flagsmith_feature_name=proposal.flagsmith_feature_name,
    ))
    await db.commit()

    return await execute_proposal(proposal_id, retry_req, db, settings, attempt=attempt)


async def compensate_proposal(
    proposal_id: str,
    db: AsyncSession,
    settings: Settings,
) -> ProposalModel:
    """
    Compensate a proposal in PARTIAL_FAILURE by soft-disabling any created
    Flagsmith feature in all environments and transitioning PARTIAL_FAILURE → ROLLED_BACK.
    """
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise ValueError(f"Proposal {proposal_id} not found.")
    if proposal.status != ProposalStatus.PARTIAL_FAILURE:
        raise ValueError(
            f"Proposal {proposal_id} is in status {proposal.status.value!r}; "
            "compensate is only valid for PARTIAL_FAILURE."
        )

    new_states: dict[str, bool] = {}
    if proposal.flagsmith_feature_id:
        async with FlagsmithClient(settings) as fs:
            for env in settings.environments:
                try:
                    patched = await fs.set_feature_enabled_in_env(
                        env_key=env.key,
                        env_name=env.name,
                        feature_id=proposal.flagsmith_feature_id,
                        enabled=False,
                    )
                    new_states[env.name] = patched.enabled
                except FlagsmithError as exc:
                    logger.warning(
                        "Compensate: could not disable '%s' in '%s': %s",
                        proposal.flagsmith_feature_name, env.name, exc,
                    )

    proposal.set_status(ProposalStatus.ROLLED_BACK)
    db.add(AuditLogModel(
        proposal_id=proposal.id,
        action=AuditAction.ROLLBACK_SOFT,
        pr_url=proposal.pr_url,
        actor="human",
        flagsmith_feature_id=proposal.flagsmith_feature_id,
        flagsmith_feature_name=proposal.flagsmith_feature_name,
        current_env_states=json.dumps(new_states) if new_states else None,
        is_rolled_back=True,
        rolled_back_at=_utcnow(),
        rollback_mode="soft",
        detail=json.dumps({"reason": "compensate_partial_failure"}),
    ))
    await db.commit()
    await _emit_step(
        db, proposal_id, "compensate",
        f"Compensated PARTIAL_FAILURE → ROLLED_BACK (states={new_states})",
    )
    return proposal


# ─────────────────────────────────────────────────────────────────────────────
# Low-risk optional comment (SAFE_NO_ACTION fast path)
# ─────────────────────────────────────────────────────────────────────────────

async def post_low_risk_comment(
    proposal_id: str,
    db: AsyncSession,
    settings: Settings,
) -> ProposalModel:
    """
    Post an optional 'Low risk — no feature flag required' comment on a PR
    whose proposal reached SAFE_NO_ACTION.
    """
    proposal = await db.get(ProposalModel, proposal_id)
    if not proposal:
        raise ValueError(f"Proposal {proposal_id} not found.")
    if proposal.status != ProposalStatus.SAFE_NO_ACTION:
        raise ValueError("Low-risk comment is only available for SAFE_NO_ACTION proposals.")
    if proposal.github_comment_id:
        return proposal

    owner, repo = proposal.repo_full_name.split("/", 1)
    report = proposal.report_dict() or {}
    score = report.get("score", 0)
    body = (
        f"## 🟢 FlagGuard Risk Analysis — Low Risk ({score}/100)\n\n"
        "No high-risk deployment signals requiring a feature flag were detected.\n\n"
        "_Generated by FlagGuard_"
    )
    async with GitHubClient(settings) as gh:
        comment = await gh.post_issue_comment(owner, repo, proposal.pr_number, body=body)
        proposal.github_comment_id = comment.id
        proposal.github_comment_url = comment.html_url

    await db.commit()
    await _emit_step(db, proposal_id, "low_risk_comment", f"Posted comment: {proposal.github_comment_url}")
    return proposal


# ─────────────────────────────────────────────────────────────────────────────
# Rollback
# ─────────────────────────────────────────────────────────────────────────────

async def rollback_proposal(
    audit_id: str,
    mode: str,
    confirm_hard: bool,
    db: AsyncSession,
    settings: Settings,
) -> dict:
    """
    Rollback a completed (or partially failed) execution.

    soft: PATCH all env states to disabled; store previous states.
    hard: DELETE feature from Flagsmith + append rollback notice to PR comment.
          Requires confirm_hard=True.

    Returns a summary dict.
    """
    audit = await db.get(AuditLogModel, audit_id)
    if not audit:
        raise ValueError(f"Audit entry {audit_id} not found.")
    if audit.is_rolled_back:
        raise ValueError(f"Audit entry {audit_id} has already been rolled back.")

    proposal = await db.get(ProposalModel, audit.proposal_id)
    if not proposal:
        raise ValueError(f"Proposal {audit.proposal_id} not found.")

    if mode == "hard" and not confirm_hard:
        raise ValueError(
            "Hard rollback requires confirm_hard=True in the request body. "
            "This action is IRREVERSIBLE — the Flagsmith feature will be permanently deleted."
        )

    owner, repo = proposal.repo_full_name.split("/", 1)

    if mode == "soft":
        prev: dict[str, bool] = json.loads(audit.current_env_states or "{}")
        new_states: dict[str, bool] = {}

        if audit.flagsmith_feature_id:
            async with FlagsmithClient(settings) as fs:
                for env in settings.environments:
                    try:
                        patched = await fs.set_feature_enabled_in_env(
                            env_key=env.key,
                            env_name=env.name,
                            feature_id=audit.flagsmith_feature_id,
                            enabled=False,
                        )
                        new_states[env.name] = patched.enabled
                    except FlagsmithError as exc:
                        logger.warning(
                            "Could not disable '%s' in '%s': %s",
                            audit.flagsmith_feature_name, env.name, exc,
                        )

        if proposal.github_comment_id:
            try:
                async with GitHubClient(settings) as gh:
                    comment_body = (
                        await _fetch_comment_body(gh, owner, repo, proposal.github_comment_id)
                        or ""
                    )
                    updated_body = (
                        comment_body
                        + f"\n\n---\n> ⏪ **FlagGuard soft rollback applied** at "
                        f"{_utcnow().isoformat()} — flag `{audit.flagsmith_feature_name}` "
                        "disabled in all environments."
                    )
                    await gh.patch_issue_comment(
                        owner, repo, proposal.github_comment_id, body=updated_body
                    )
            except Exception as exc:
                logger.warning("Could not update PR comment: %s", exc)

        audit.previous_env_states = json.dumps(prev)
        audit.current_env_states = json.dumps(new_states)
        audit.is_rolled_back = True
        audit.rolled_back_at = _utcnow()
        audit.rollback_mode = "soft"

        if proposal.status != ProposalStatus.ROLLED_BACK:
            proposal.set_status(ProposalStatus.ROLLED_BACK)

        db.add(AuditLogModel(
            proposal_id=proposal.id,
            action=AuditAction.ROLLBACK_SOFT,
            pr_url=proposal.pr_url,
            actor="human",
            flagsmith_feature_id=audit.flagsmith_feature_id,
            flagsmith_feature_name=audit.flagsmith_feature_name,
            previous_env_states=json.dumps(prev),
            current_env_states=json.dumps(new_states),
        ))
        await db.commit()
        return {"mode": "soft", "new_states": new_states}

    # Hard rollback
    if audit.flagsmith_feature_id:
        async with FlagsmithClient(settings) as fs:
            await fs.delete_feature(audit.flagsmith_feature_id)

    if proposal.github_comment_id:
        try:
            async with GitHubClient(settings) as gh:
                comment_body = (
                    await _fetch_comment_body(gh, owner, repo, proposal.github_comment_id) or ""
                )
                updated = (
                    comment_body
                    + f"\n\n---\n> 💥 **FlagGuard HARD rollback applied** at "
                    f"{_utcnow().isoformat()} — flag `{audit.flagsmith_feature_name}` "
                    "has been permanently deleted from Flagsmith."
                )
                await gh.patch_issue_comment(
                    owner, repo, proposal.github_comment_id, body=updated
                )
        except Exception as exc:
            logger.warning("Could not update PR comment after hard rollback: %s", exc)

    audit.is_rolled_back = True
    audit.rolled_back_at = _utcnow()
    audit.rollback_mode = "hard"
    if proposal.status != ProposalStatus.ROLLED_BACK:
        proposal.set_status(ProposalStatus.ROLLED_BACK)

    db.add(AuditLogModel(
        proposal_id=proposal.id,
        action=AuditAction.ROLLBACK_HARD,
        pr_url=proposal.pr_url,
        actor="human",
        flagsmith_feature_id=audit.flagsmith_feature_id,
        flagsmith_feature_name=audit.flagsmith_feature_name,
    ))
    await db.commit()
    return {"mode": "hard", "feature_deleted": True}


async def _fetch_comment_body(gh: GitHubClient, owner: str, repo: str, comment_id: int) -> str | None:
    """Fetch the current body of a GitHub issue comment."""
    try:
        resp = await gh._http.get(f"/repos/{owner}/{repo}/issues/comments/{comment_id}")
        if resp.is_success:
            return resp.json().get("body", "")
    except Exception:
        pass
    return None
