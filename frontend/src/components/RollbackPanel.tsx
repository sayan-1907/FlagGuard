import { useState } from 'react'
import { RotateCcw, Trash2, AlertTriangle, ShieldOff } from 'lucide-react'
import { rollbackAuditEntry, retryProposal, compensateProposal } from '../api/client'
import type { ProposalSchema } from '../types'
import { cn } from '../lib/utils'

interface Props {
  proposal: ProposalSchema
  auditId?: string
  onUpdate: (p: ProposalSchema) => void
}

export function RollbackPanel({ proposal, auditId, onUpdate }: Props) {
  const [mode, setMode] = useState<'soft' | 'hard' | null>(null)
  const [confirmHard, setConfirmHard] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  const canRollback = proposal.status === 'EXECUTED' && !!auditId
  const canRecoverPartial = proposal.status === 'PARTIAL_FAILURE'

  const handleRetry = async () => {
    setLoading(true)
    setError(null)
    try {
      const updated = await retryProposal(proposal.id)
      onUpdate(updated)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  const handleCompensate = async () => {
    setLoading(true)
    setError(null)
    try {
      const updated = await compensateProposal(proposal.id)
      onUpdate(updated)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  const handleRollback = async () => {
    if (!auditId || !mode) return
    setLoading(true)
    setError(null)
    try {
      await rollbackAuditEntry(auditId, {
        mode,
        confirm_hard: mode === 'hard' ? confirmHard : undefined,
      })
      setDone(true)
      onUpdate({ ...proposal, status: 'ROLLED_BACK' })
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  if (!canRollback && !canRecoverPartial) return null
  if (done) {
    return (
      <div className="rounded-lg border border-purple-700/50 bg-purple-900/10 px-4 py-3 text-purple-300 text-sm">
        ✓ Rollback completed ({mode}).
      </div>
    )
  }

  return (
    <div className="rounded-xl border border-zinc-700 bg-zinc-900/50 p-4 space-y-3">
      <h4 className="text-sm font-semibold text-zinc-300 flex items-center gap-2">
        <RotateCcw size={14} className="text-purple-400" /> Recovery & Rollback
      </h4>

      <div className="flex flex-wrap gap-2">
        {canRecoverPartial && (
          <>
            <button
              onClick={handleRetry}
              disabled={loading}
              className={cn(
                'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors',
                'bg-blue-700/20 hover:bg-blue-700/40 text-blue-300 border border-blue-700/40',
                loading && 'opacity-50 cursor-not-allowed'
              )}
            >
              <RotateCcw size={13} /> Retry Failed Step
            </button>
            <button
              onClick={handleCompensate}
              disabled={loading}
              className={cn(
                'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors',
                'bg-amber-700/20 hover:bg-amber-700/40 text-amber-300 border border-amber-700/40',
                loading && 'opacity-50 cursor-not-allowed'
              )}
            >
              <ShieldOff size={13} /> Compensate (soft rollback)
            </button>
          </>
        )}
        {canRollback && (
          <>
            <button
              onClick={() => setMode('soft')}
              disabled={loading || mode === 'soft'}
              className={cn(
                'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors',
                'bg-amber-700/20 hover:bg-amber-700/40 text-amber-300 border border-amber-700/40',
                mode === 'soft' && 'ring-1 ring-amber-500',
                loading && 'opacity-50 cursor-not-allowed'
              )}
            >
              <RotateCcw size={13} /> Soft Rollback (disable flag)
            </button>
            <button
              onClick={() => setMode('hard')}
              disabled={loading || mode === 'hard'}
              className={cn(
                'flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm font-medium transition-colors',
                'bg-rose-700/20 hover:bg-rose-700/40 text-rose-300 border border-rose-700/40',
                mode === 'hard' && 'ring-1 ring-rose-500',
                loading && 'opacity-50 cursor-not-allowed'
              )}
            >
              <Trash2 size={13} /> Hard Rollback (delete flag)
            </button>
          </>
        )}
      </div>

      {mode === 'hard' && (
        <label className="flex items-start gap-2 text-sm text-rose-300 cursor-pointer">
          <input
            type="checkbox"
            checked={confirmHard}
            onChange={e => setConfirmHard(e.target.checked)}
            className="accent-rose-500 mt-0.5 shrink-0"
          />
          I confirm I want to <strong>permanently delete</strong> this Flagsmith feature.
          This cannot be undone.
        </label>
      )}

      {mode && (
        <div className="flex items-center gap-2 p-3 rounded-lg bg-zinc-800/60 border border-zinc-700 text-xs text-zinc-400">
          <AlertTriangle size={12} className="text-amber-400 shrink-0" />
          {mode === 'soft'
            ? 'Soft rollback: disables the flag in all environments and updates the GitHub PR comment.'
            : 'Hard rollback: permanently deletes the Flagsmith feature. Requires confirmation.'}
        </div>
      )}

      {error && (
        <p className="text-rose-400 text-xs bg-rose-900/20 border border-rose-700/40 rounded px-3 py-2">{error}</p>
      )}

      {mode && (
        <button
          onClick={handleRollback}
          disabled={loading || (mode === 'hard' && !confirmHard)}
          className={cn(
            'w-full py-2 rounded-lg text-sm font-semibold transition-colors',
            mode === 'soft'
              ? 'bg-amber-700 hover:bg-amber-600 text-white'
              : 'bg-rose-700 hover:bg-rose-600 text-white',
            (loading || (mode === 'hard' && !confirmHard)) && 'opacity-50 cursor-not-allowed'
          )}
        >
          {loading ? 'Processing…' : `Confirm ${mode === 'soft' ? 'Soft' : 'Hard'} Rollback`}
        </button>
      )}
    </div>
  )
}
