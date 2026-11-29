import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Shield, ExternalLink, RotateCcw, Trash2 } from 'lucide-react'
import { getAuditLog, rollbackAuditEntry } from '../api/client'
import type { AuditLogSchema } from '../types'
import { cn, relativeTime } from '../lib/utils'

export function AuditLog() {
  const { data: entries = [], isLoading } = useQuery({
    queryKey: ['audit-log'],
    queryFn: getAuditLog,
    refetchInterval: 10000,
  })

  if (isLoading) {
    return <div className="text-zinc-500 text-sm animate-pulse">Loading audit log…</div>
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3">
        <Shield size={18} className="text-zinc-400" />
        <h2 className="text-lg font-semibold text-zinc-100">Audit Log</h2>
        <span className="text-sm text-zinc-500">({entries.length} entries)</span>
      </div>

      {entries.length === 0 ? (
        <div className="text-center py-16 text-zinc-600">
          <Shield size={32} className="mx-auto mb-3 opacity-30" />
          <p className="text-sm">No audit entries yet.</p>
        </div>
      ) : (
        <div className="rounded-xl border border-zinc-800 overflow-hidden">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-zinc-800 bg-zinc-900/80 text-xs text-zinc-500 uppercase tracking-wider">
                <th className="text-left px-4 py-3">Proposal</th>
                <th className="text-left px-4 py-3">Action</th>
                <th className="text-left px-4 py-3">Flag</th>
                <th className="text-left px-4 py-3 hidden md:table-cell">GitHub</th>
                <th className="text-left px-4 py-3 hidden sm:table-cell">Rollback</th>
                <th className="text-left px-4 py-3 hidden sm:table-cell">Time</th>
                <th className="px-4 py-3">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-800">
              {entries.map(entry => <AuditRow key={entry.id} entry={entry} />)}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function AuditRow({ entry }: { entry: AuditLogSchema }) {
  const qc = useQueryClient()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const canRollback =
    !done &&
    !entry.is_rolled_back &&
    entry.flagsmith_feature_id != null &&
    ['EXECUTED', 'PARTIAL_FAILURE'].includes(entry.action)

  const handleRollback = async (mode: 'soft' | 'hard') => {
    if (mode === 'hard' && !confirm('Permanently delete this Flagsmith feature? This cannot be undone.')) return
    setLoading(true)
    setError(null)
    try {
      await rollbackAuditEntry(entry.id, { mode, confirm_hard: mode === 'hard' })
      setDone(true)
      qc.invalidateQueries({ queryKey: ['audit-log'] })
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  return (
    <tr className="hover:bg-zinc-800/20 transition-colors">
      <td className="px-4 py-3">
        <Link to={`/proposals/${entry.proposal_id}`} className="text-blue-400 hover:text-blue-300 text-xs font-mono">
          {entry.proposal_id.slice(0, 8)}
        </Link>
        <div className="text-xs text-zinc-600 truncate max-w-[180px]">
          <a href={entry.pr_url} target="_blank" rel="noopener noreferrer" className="hover:text-zinc-400 flex items-center gap-1">
            <ExternalLink size={10} /> {entry.pr_url.replace('https://github.com/', '')}
          </a>
        </div>
      </td>
      <td className="px-4 py-3">
        <span className="text-xs font-mono text-zinc-300">{entry.action}</span>
        <div className="text-[11px] text-zinc-600">{entry.actor}</div>
      </td>
      <td className="px-4 py-3">
        {entry.flagsmith_feature_name ? (
          <span className="text-xs font-mono text-emerald-300">{entry.flagsmith_feature_name}</span>
        ) : (
          <span className="text-zinc-600 text-xs">—</span>
        )}
      </td>
      <td className="px-4 py-3 hidden md:table-cell">
        <div className="flex gap-2 text-xs text-zinc-500">
          {entry.github_review_id != null && <span>Review #{entry.github_review_id}</span>}
          {entry.github_comment_id != null && <span>Comment #{entry.github_comment_id}</span>}
          {entry.github_review_id == null && entry.github_comment_id == null && <span className="text-zinc-700">—</span>}
        </div>
      </td>
      <td className="px-4 py-3 hidden sm:table-cell">
        <span className={cn(
          'text-xs font-medium',
          entry.is_rolled_back || done ? 'text-purple-400' : 'text-zinc-500'
        )}>
          {entry.is_rolled_back || done ? `rolled back (${entry.rollback_mode ?? 'soft'})` : 'active'}
        </span>
      </td>
      <td className="px-4 py-3 hidden sm:table-cell text-xs text-zinc-500">
        {relativeTime(entry.created_at)}
      </td>
      <td className="px-4 py-3">
        {done || entry.is_rolled_back ? (
          <span className="text-xs text-purple-400">Rolled back</span>
        ) : !canRollback ? (
          <span className="text-xs text-zinc-600">—</span>
        ) : (
          <div className="flex gap-1">
            <button
              onClick={() => handleRollback('soft')}
              disabled={loading}
              title="Soft rollback (disable flag)"
              className="p-1.5 rounded text-zinc-500 hover:text-amber-300 hover:bg-amber-900/20 transition-colors disabled:opacity-40"
            >
              <RotateCcw size={13} />
            </button>
            <button
              onClick={() => handleRollback('hard')}
              disabled={loading}
              title="Hard rollback (delete flag)"
              className="p-1.5 rounded text-zinc-500 hover:text-rose-300 hover:bg-rose-900/20 transition-colors disabled:opacity-40"
            >
              <Trash2 size={13} />
            </button>
          </div>
        )}
        {error && <p className="text-rose-400 text-xs mt-0.5">{error}</p>}
      </td>
    </tr>
  )
}
