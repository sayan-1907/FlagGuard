import { useState } from 'react'
import { useParams, useNavigate, Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowLeft, ExternalLink, RefreshCw, Flag, FileCode,
  AlertCircle, CheckCircle2, Terminal, MessageSquarePlus
} from 'lucide-react'
import { getProposal, postLowRiskComment } from '../api/client'
import type { ProposalSchema, RiskTier } from '../types'
import { cn, statusColor, statusDot, tierBg, shortSha, relativeTime } from '../lib/utils'
import { RiskGauge } from '../components/RiskGauge'
import { RiskReportCard } from '../components/RiskReportCard'
import { RemediationView } from '../components/RemediationView'
import { ApprovalGate } from '../components/ApprovalGate'
import { TraceStream } from '../components/TraceStream'
import { ExecutionTimeline } from '../components/ExecutionTimeline'
import { RollbackPanel } from '../components/RollbackPanel'

type Tab = 'report' | 'remediation' | 'trace' | 'steps'

export function ProposalDetail() {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const [tab, setTab] = useState<Tab>('report')
  const [localProposal, setLocalProposal] = useState<ProposalSchema | null>(null)
  const [commentLoading, setCommentLoading] = useState(false)
  const [commentError, setCommentError] = useState<string | null>(null)

  const { data: fetched, isLoading, error, refetch } = useQuery({
    queryKey: ['proposal', id],
    queryFn: () => getProposal(id!),
    refetchInterval: (query) => {
      const p = localProposal ?? query.state.data
      if (!p) return 3000
      return ['ANALYZING', 'EXECUTING'].includes(p.status) ? 2000 : false
    },
    enabled: Boolean(id),
  })

  const proposal = localProposal ?? fetched

  const handleUpdate = (p: ProposalSchema) => {
    setLocalProposal(p)
    refetch()
  }

  const handleLowRiskComment = async () => {
    if (!proposal) return
    setCommentLoading(true)
    setCommentError(null)
    try {
      const updated = await postLowRiskComment(proposal.id)
      handleUpdate(updated)
    } catch (e: unknown) {
      setCommentError(e instanceof Error ? e.message : String(e))
    } finally {
      setCommentLoading(false)
    }
  }

  if (isLoading) {
    return <div className="text-zinc-500 text-sm animate-pulse pt-10 text-center">Loading proposal…</div>
  }
  if (error || !proposal) {
    return (
      <div className="text-rose-400 text-sm pt-10 text-center">
        Failed to load proposal {id}.
        <button onClick={() => navigate(-1)} className="ml-2 text-zinc-400 underline">Go back</button>
      </div>
    )
  }

  const report = proposal.report
  const remediation = proposal.remediation
  const isActive = ['ANALYZING', 'EXECUTING'].includes(proposal.status)

  // Latest executed audit entry (for rollback button)
  const executedAudit = proposal.audit_entries.find(
    a => a.action === 'EXECUTED' && !a.is_rolled_back
  ) ?? proposal.audit_entries.find(a => !a.is_rolled_back && a.flagsmith_feature_id != null)

  const tabs: Array<{ key: Tab; label: string; count?: number }> = [
    { key: 'report', label: 'Risk Report', count: report?.signals.length },
    { key: 'remediation', label: 'Remediation', count: remediation ? 1 : 0 },
    { key: 'steps', label: 'Execution', count: proposal.execution_steps.length },
    { key: 'trace', label: 'Trace Log' },
  ]

  return (
    <div className="space-y-5 max-w-5xl">
      {/* Back + header */}
      <div className="flex items-start gap-4">
        <button
          onClick={() => navigate(-1)}
          className="mt-0.5 text-zinc-500 hover:text-zinc-200 transition-colors"
        >
          <ArrowLeft size={18} />
        </button>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-3 flex-wrap">
            <h1 className="text-lg font-semibold text-zinc-100 font-mono">
              Proposal {proposal.id.slice(0, 8)}
              {proposal.pr_number ? <span className="text-zinc-500 ml-2">· PR #{proposal.pr_number}</span> : null}
            </h1>
            <span className={cn('inline-flex items-center gap-1.5 text-xs font-medium', statusColor(proposal.status))}>
              <span className={cn('h-1.5 w-1.5 rounded-full', statusDot(proposal.status))} />
              {proposal.status.replace(/_/g, ' ')}
            </span>
          </div>
          <div className="flex items-center gap-3 mt-1 flex-wrap">
            <a
              href={proposal.pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-blue-400 hover:text-blue-300 flex items-center gap-1 font-mono"
            >
              <ExternalLink size={11} />
              {proposal.pr_url}
            </a>
            {proposal.head_sha && (
              <span className="text-xs text-zinc-600 font-mono">
                SHA: {shortSha(proposal.head_sha)}
              </span>
            )}
            <span className="text-xs text-zinc-600">{relativeTime(proposal.created_at)}</span>
          </div>
        </div>
        <button
          onClick={() => refetch()}
          className="text-zinc-500 hover:text-zinc-200 transition-colors mt-0.5"
          title="Refresh"
        >
          <RefreshCw size={15} className={isActive ? 'animate-spin' : ''} />
        </button>
      </div>

      {/* Error detail */}
      {proposal.error_detail && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-700/40 bg-rose-900/10 px-4 py-3 text-sm text-rose-300">
          <AlertCircle size={15} className="shrink-0 mt-0.5" />
          {proposal.error_detail}
        </div>
      )}

      {/* Safe no-action + optional Low risk comment */}
      {proposal.status === 'SAFE_NO_ACTION' && (
        <div className="flex items-center justify-between gap-3 flex-wrap rounded-lg border border-emerald-700/40 bg-emerald-900/10 px-4 py-3 text-sm text-emerald-300">
          <div className="flex items-center gap-2">
            <CheckCircle2 size={15} className="shrink-0" />
            <span>This PR scored below the flag threshold. No feature flag is required.</span>
          </div>
          {proposal.github_comment_url ? (
            <a
              href={proposal.github_comment_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-blue-300 hover:text-blue-200 flex items-center gap-1"
            >
              <ExternalLink size={11} /> Low-risk comment posted
            </a>
          ) : (
            <button
              onClick={handleLowRiskComment}
              disabled={commentLoading}
              className="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded-lg bg-emerald-800/40 hover:bg-emerald-800/60 border border-emerald-700/50 text-emerald-200 transition-colors disabled:opacity-50"
            >
              <MessageSquarePlus size={12} />
              {commentLoading ? 'Posting…' : 'Post "Low risk" comment'}
            </button>
          )}
        </div>
      )}
      {commentError && (
        <p className="text-xs text-rose-400">{commentError}</p>
      )}

      {/* Score row */}
      {report && (
        <div className={cn('rounded-xl p-5 flex items-center gap-6 flex-wrap', tierBg(report.tier as RiskTier))}>
          <RiskGauge score={report.score} tier={report.tier as RiskTier} size="lg" />
          <div className="flex-1 space-y-2">
            <div className="text-sm text-zinc-400">
              {report.signals.length} signal{report.signals.length !== 1 ? 's' : ''} detected
              {report.requires_flag && (
                <span className="ml-2 text-amber-300 font-medium">· Flag required</span>
              )}
              {report.total_files_examined > 0 && (
                <span className="ml-2 text-zinc-500 text-xs">
                  ({report.total_files_examined} files examined, {report.skipped_files} skipped)
                </span>
              )}
            </div>
            {report.reasoning.length > 0 && (
              <ul className="text-xs text-zinc-400 space-y-0.5">
                {report.reasoning.slice(0, 3).map((r, i) => (
                  <li key={i} className="flex items-start gap-1.5">
                    <span className="text-zinc-600 shrink-0 mt-0.5">•</span>
                    {r}
                  </li>
                ))}
              </ul>
            )}
            {remediation && (
              <div className="text-xs font-mono bg-zinc-900/60 rounded px-2 py-1 border border-zinc-700 inline-block">
                <Flag size={11} className="inline mr-1 text-emerald-400" />
                {remediation.flag_name}
                {remediation.conflict_has_collision && (
                  <span className="text-amber-400 ml-2">
                    ({remediation.conflict_reuse_existing
                      ? 'existing flag matched'
                      : `suggested: ${remediation.conflict_suggested_name}`})
                  </span>
                )}
              </div>
            )}
            {report.truncated_files && report.truncated_files.length > 0 && (
              <div className="text-xs text-zinc-500 flex items-center gap-1">
                <FileCode size={11} />
                Truncated: {report.truncated_files.join(', ')}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Approval gate */}
      {proposal.status === 'PENDING_APPROVAL' && (
        <ApprovalGate proposal={proposal} onUpdate={handleUpdate} />
      )}

      {/* Executed links */}
      {proposal.status === 'EXECUTED' && (
        <div className="flex gap-3 flex-wrap">
          {proposal.flagsmith_feature_name && (
            <div className="text-xs bg-emerald-900/20 border border-emerald-700/40 rounded-lg px-3 py-2 text-emerald-300 font-mono">
              <Flag size={11} className="inline mr-1" />
              {proposal.flagsmith_feature_name}
              {proposal.flagsmith_feature_id != null && ` (id: ${proposal.flagsmith_feature_id})`}
            </div>
          )}
          {proposal.github_review_id != null && (
            <a
              href={proposal.github_review_url ?? proposal.pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs bg-blue-900/20 border border-blue-700/40 rounded-lg px-3 py-2 text-blue-300 hover:text-blue-200 flex items-center gap-1.5"
            >
              <Terminal size={11} />
              GitHub review #{proposal.github_review_id}
              <ExternalLink size={10} />
            </a>
          )}
          {proposal.github_comment_id != null && (
            <a
              href={proposal.github_comment_url ?? proposal.pr_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs bg-blue-900/20 border border-blue-700/40 rounded-lg px-3 py-2 text-blue-300 hover:text-blue-200 flex items-center gap-1.5"
            >
              <ExternalLink size={10} />
              Summary comment #{proposal.github_comment_id}
            </a>
          )}
        </div>
      )}

      {/* Rollback / Recovery panel */}
      <RollbackPanel proposal={proposal} auditId={executedAudit?.id} onUpdate={handleUpdate} />

      {/* Tabs */}
      <div className="border-b border-zinc-800 flex gap-0">
        {tabs.map(t => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={cn(
              'px-4 py-2.5 text-sm font-medium border-b-2 transition-colors',
              tab === t.key
                ? 'border-emerald-500 text-emerald-400'
                : 'border-transparent text-zinc-500 hover:text-zinc-300'
            )}
          >
            {t.label}
            {t.count !== undefined && t.count > 0 && (
              <span className={cn(
                'ml-1.5 text-xs px-1.5 py-0.5 rounded-full',
                tab === t.key ? 'bg-emerald-900/50 text-emerald-300' : 'bg-zinc-800 text-zinc-500'
              )}>
                {t.count}
              </span>
            )}
          </button>
        ))}
      </div>

      {/* Tab content */}
      <div>
        {tab === 'report' && (
          report
            ? <RiskReportCard
                signals={report.signals}
                repoFullName={proposal.repo_full_name}
                headSha={proposal.head_sha}
              />
            : <p className="text-sm text-zinc-500 italic">Analysis not complete yet.</p>
        )}

        {tab === 'remediation' && (
          remediation
            ? <RemediationView remediation={remediation} sdkWarning={report?.sdk_missing_warning} />
            : <p className="text-sm text-zinc-500 italic">
                {report?.requires_flag
                  ? 'Remediation draft failed validation — see trace log for details.'
                  : 'No remediation required (score below threshold).'}
              </p>
        )}

        {tab === 'steps' && (
          proposal.execution_steps.length > 0
            ? <ExecutionTimeline steps={proposal.execution_steps} />
            : <p className="text-sm text-zinc-500 italic">No execution steps yet.</p>
        )}

        {tab === 'trace' && (
          <TraceStream
            proposalId={proposal.id}
            active={isActive || tab === 'trace'}
            streaming={isActive}
          />
        )}
      </div>

      {/* Audit log link */}
      <div className="pt-2 border-t border-zinc-800">
        <Link to="/audit" className="text-xs text-zinc-600 hover:text-zinc-400 transition-colors">
          View full audit log →
        </Link>
      </div>
    </div>
  )
}
