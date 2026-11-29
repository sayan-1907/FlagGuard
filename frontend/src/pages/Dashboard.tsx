import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { Search, Plus, ChevronRight, GitPullRequest, Clock } from 'lucide-react'
import { analyzePR, listProposals } from '../api/client'
import type { ProposalSchema, ProposalStatus, RiskTier } from '../types'
import { cn, statusColor, statusDot, relativeTime } from '../lib/utils'
import { RiskGauge } from '../components/RiskGauge'

const STATUS_FILTERS: Array<{ label: string; values: ProposalStatus[] | null }> = [
  { label: 'All', values: null },
  { label: 'Pending', values: ['PENDING_APPROVAL'] },
  { label: 'Analyzing', values: ['ANALYZING'] },
  { label: 'Executed', values: ['EXECUTED'] },
  { label: 'Issues', values: ['PARTIAL_FAILURE', 'FAILED_ANALYSIS', 'STALE'] },
]

function StatusBadge({ status }: { status: ProposalStatus }) {
  return (
    <span className={cn('inline-flex items-center gap-1.5 text-xs font-medium', statusColor(status))}>
      <span className={cn('h-1.5 w-1.5 rounded-full', statusDot(status))} />
      {status.replace(/_/g, ' ')}
    </span>
  )
}

function PrInputBar({ onSubmit, loading }: { onSubmit: (url: string) => void; loading: boolean }) {
  const [url, setUrl] = useState('')
  return (
    <form
      onSubmit={e => { e.preventDefault(); if (url.trim()) onSubmit(url.trim()) }}
      className="flex gap-2"
    >
      <div className="flex-1 relative">
        <GitPullRequest size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
        <input
          value={url}
          onChange={e => setUrl(e.target.value)}
          placeholder="https://github.com/owner/repo/pull/123"
          className="w-full bg-zinc-900 border border-zinc-700 rounded-lg pl-9 pr-4 py-2.5 text-sm font-mono text-zinc-100 placeholder:text-zinc-600 focus:outline-none focus:border-emerald-500 focus:ring-1 focus:ring-emerald-500/30"
        />
      </div>
      <button
        type="submit"
        disabled={loading || !url.trim()}
        className={cn(
          'flex items-center gap-2 px-4 py-2.5 rounded-lg text-sm font-semibold text-white transition-colors',
          'bg-emerald-600 hover:bg-emerald-500',
          (loading || !url.trim()) && 'opacity-50 cursor-not-allowed'
        )}
      >
        <Plus size={15} />
        {loading ? 'Submitting…' : 'Analyze PR'}
      </button>
    </form>
  )
}

export function Dashboard() {
  const navigate = useNavigate()
  const [filterStatus, setFilterStatus] = useState<ProposalStatus[] | null>(null)
  const [search, setSearch] = useState('')
  const [analyzing, setAnalyzing] = useState(false)
  const [analyzeError, setAnalyzeError] = useState<string | null>(null)

  const { data: proposals = [], isLoading, refetch } = useQuery({
    queryKey: ['proposals'],
    queryFn: listProposals,
    refetchInterval: 5000,  // poll every 5s to catch status updates
  })

  const handleAnalyze = async (url: string) => {
    setAnalyzing(true)
    setAnalyzeError(null)
    try {
      const { proposal_id } = await analyzePR({ pr_url: url })
      await refetch()
      navigate(`/proposals/${proposal_id}`)
    } catch (e: unknown) {
      setAnalyzeError(e instanceof Error ? e.message : String(e))
    } finally {
      setAnalyzing(false)
    }
  }

  const filtered = proposals.filter(p => {
    const matchStatus = !filterStatus || filterStatus.includes(p.status)
    const matchSearch = !search || p.pr_url.toLowerCase().includes(search.toLowerCase()) ||
      p.repo_full_name?.toLowerCase().includes(search.toLowerCase())
    return matchStatus && matchSearch
  })

  const pendingCount = proposals.filter(p => p.status === 'PENDING_APPROVAL').length

  return (
    <div className="space-y-6">
      {/* Title row */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-semibold text-zinc-100">Dashboard</h1>
          <p className="text-sm text-zinc-500 mt-0.5">
            {proposals.length} proposals
            {pendingCount > 0 && (
              <span className="ml-2 text-amber-400 font-medium">· {pendingCount} awaiting approval</span>
            )}
          </p>
        </div>
      </div>

      {/* PR input */}
      <PrInputBar onSubmit={handleAnalyze} loading={analyzing} />
      {analyzeError && (
        <p className="text-rose-400 text-sm">{analyzeError}</p>
      )}

      {/* Filters + search */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="flex gap-1">
          {STATUS_FILTERS.map(f => (
            <button
              key={f.label}
              onClick={() => setFilterStatus(f.values)}
              className={cn(
                'px-3 py-1 rounded-full text-xs font-medium transition-colors',
                JSON.stringify(filterStatus) === JSON.stringify(f.values)
                  ? 'bg-zinc-700 text-zinc-100'
                  : 'text-zinc-500 hover:text-zinc-300 hover:bg-zinc-800'
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
        <div className="relative ml-auto">
          <Search size={13} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-zinc-500" />
          <input
            value={search}
            onChange={e => setSearch(e.target.value)}
            placeholder="Filter repos…"
            className="bg-zinc-900 border border-zinc-800 rounded-lg pl-7 pr-3 py-1.5 text-sm text-zinc-300 placeholder:text-zinc-600 focus:outline-none focus:border-zinc-600 w-48"
          />
        </div>
      </div>

      {/* Table */}
      {isLoading ? (
        <div className="text-zinc-500 text-sm animate-pulse">Loading proposals…</div>
      ) : filtered.length === 0 ? (
        <div className="text-center py-16 text-zinc-600">
          <GitPullRequest size={32} className="mx-auto mb-3 opacity-30" />
          <p className="text-sm">No proposals yet. Paste a PR URL above to get started.</p>
        </div>
      ) : (
        <div className="rounded-xl border border-zinc-800 overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-zinc-800 bg-zinc-900/80 text-xs text-zinc-500 uppercase tracking-wider">
                <th className="text-left px-4 py-3">PR</th>
                <th className="text-left px-4 py-3">Status</th>
                <th className="text-left px-4 py-3">Risk</th>
                <th className="text-left px-4 py-3 hidden sm:table-cell">
                  <Clock size={11} className="inline mr-1" />When
                </th>
                <th className="px-4 py-3" />
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {filtered.map(p => <ProposalRow key={p.id} proposal={p} />)}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function ProposalRow({ proposal: p }: { proposal: ProposalSchema }) {
  const prNum = p.pr_number ? `#${p.pr_number}` : ''
  const repo = p.repo_full_name ?? new URL(p.pr_url).pathname.split('/').slice(1, 3).join('/')

  return (
    <tr className="hover:bg-zinc-800/30 transition-colors group">
      <td className="px-4 py-3">
        <div className="font-mono text-xs text-zinc-400">{repo}</div>
        <div className="text-zinc-200 text-sm font-medium">{prNum}</div>
        <a
          href={p.pr_url}
          target="_blank"
          rel="noopener noreferrer"
          className="text-xs text-zinc-600 hover:text-blue-400 truncate block max-w-xs"
        >
          {p.pr_url}
        </a>
      </td>
      <td className="px-4 py-3">
        <StatusBadge status={p.status} />
      </td>
      <td className="px-4 py-3">
        {p.report ? (
          <div className="flex items-center gap-2">
            <RiskGauge score={p.report.score} tier={p.report.tier as RiskTier} size="sm" />
          </div>
        ) : (
          <span className="text-zinc-600 text-xs">—</span>
        )}
      </td>
      <td className="px-4 py-3 hidden sm:table-cell text-xs text-zinc-500">
        {relativeTime(p.created_at)}
      </td>
      <td className="px-4 py-3">
        <Link
          to={`/proposals/${p.id}`}
          className={cn(
            'flex items-center gap-1 text-xs font-medium text-zinc-500 hover:text-zinc-200 transition-colors',
            'opacity-0 group-hover:opacity-100'
          )}
        >
          View <ChevronRight size={13} />
        </Link>
      </td>
    </tr>
  )
}
