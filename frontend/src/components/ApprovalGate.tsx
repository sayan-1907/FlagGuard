import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { zodResolver } from '@hookform/resolvers/zod'
import { z } from 'zod'
import { ShieldCheck, ShieldX, AlertTriangle, Lock } from 'lucide-react'
import { approveProposal, rejectProposal } from '../api/client'
import type { ProposalSchema, ActionMode, RolloutMode } from '../types'
import { cn } from '../lib/utils'

const schema = z.object({
  flag_name: z.string().regex(/^[a-z][a-z0-9_]{2,63}$/).optional().or(z.literal('')),
  enable_in_dev: z.boolean(),
  enable_in_prod: z.boolean(),
  confirm_production: z.boolean(),
  rollout_mode: z.enum(['dark_launch', 'kill_switch'] as const),
  action_mode: z.enum(['full', 'flag_only', 'review_only'] as const),
})
type FormData = z.infer<typeof schema>

interface Props {
  proposal: ProposalSchema
  onUpdate: (p: ProposalSchema) => void
}

export function ApprovalGate({ proposal, onUpdate }: Props) {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const remediation = proposal.remediation
  const defaultFlagName = remediation?.flag_name ?? ''
  const defaultMode: RolloutMode = remediation?.rollout_mode ?? 'dark_launch'

  const { register, handleSubmit, watch, formState: { errors } } = useForm<FormData>({
    resolver: zodResolver(schema),
    defaultValues: {
      flag_name: defaultFlagName,
      enable_in_dev: defaultMode === 'dark_launch',
      enable_in_prod: defaultMode === 'kill_switch',
      confirm_production: false,
      rollout_mode: defaultMode,
      action_mode: 'full',
    },
  })

  const enableInProd = watch('enable_in_prod')

  const onSubmit = async (data: FormData) => {
    setLoading(true)
    setError(null)
    try {
      const updated = await approveProposal(proposal.id, {
        proposal_hash: proposal.payload_hash!,
        flag_name: data.flag_name || undefined,
        enable_in_dev: data.enable_in_dev,
        enable_in_prod: data.enable_in_prod,
        confirm_production: data.confirm_production,
        rollout_mode: data.rollout_mode as RolloutMode,
        action_mode: data.action_mode as ActionMode,
      })
      onUpdate(updated)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  const handleReject = async () => {
    setLoading(true)
    setError(null)
    try {
      const updated = await rejectProposal(proposal.id)
      onUpdate(updated)
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  if (proposal.status !== 'PENDING_APPROVAL') return null

  return (
    <div className="rounded-xl border border-amber-700/50 bg-amber-900/10 p-5 space-y-5">
      {/* Header */}
      <div className="flex items-center gap-3">
        <AlertTriangle className="text-amber-400 shrink-0" size={20} />
        <div>
          <h3 className="text-amber-300 font-semibold text-sm">Approval Gate</h3>
          <p className="text-zinc-400 text-xs mt-0.5">
            Review the proposed flag and code change, then approve or reject.
            <strong className="text-amber-400"> No mutations happen until you approve.</strong>
          </p>
        </div>
      </div>

      {/* Prod lock notice */}
      <div className="flex items-center gap-2 text-xs text-zinc-500 bg-zinc-900 rounded-lg px-3 py-2 border border-zinc-800">
        <Lock size={12} className="text-rose-400" />
        Production lock is <span className="text-rose-400 font-semibold">ON</span> (server-enforced).
        Enabling in prod requires <code className="bg-zinc-800 px-1 rounded text-amber-300">confirm_production: true</code>.
      </div>

      <form onSubmit={handleSubmit(onSubmit)} className="space-y-4">
        {/* Flag name override */}
        <div className="space-y-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Flag Name</label>
          <input
            {...register('flag_name')}
            className="w-full bg-zinc-900 border border-zinc-700 rounded-lg px-3 py-2 text-sm font-mono text-zinc-100 focus:outline-none focus:border-amber-500 focus:ring-1 focus:ring-amber-500/30"
            placeholder={defaultFlagName || 'auto-generated'}
          />
          {errors.flag_name && (
            <p className="text-rose-400 text-xs">{errors.flag_name.message ?? 'Invalid flag name (^[a-z][a-z0-9_]{2,63}$)'}</p>
          )}
        </div>

        {/* Rollout mode */}
        <div className="space-y-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Rollout Mode</label>
          <select {...register('rollout_mode')} className="w-full bg-zinc-900 border border-zinc-700 rounded-lg px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-amber-500">
            <option value="dark_launch">dark_launch — Dev ON, Prod OFF (dormant new code path)</option>
            <option value="kill_switch">kill_switch — Prod ON (flag-off reverts to old behaviour)</option>
          </select>
        </div>

        {/* Action mode */}
        <div className="space-y-1">
          <label className="text-xs text-zinc-400 uppercase tracking-wider">Action Mode</label>
          <select {...register('action_mode')} className="w-full bg-zinc-900 border border-zinc-700 rounded-lg px-3 py-2 text-sm text-zinc-100 focus:outline-none focus:border-amber-500">
            <option value="full">full — Create flag + post GitHub review</option>
            <option value="flag_only">flag_only — Create flag only (skip GitHub review)</option>
            <option value="review_only">review_only — Post GitHub review only (skip flag)</option>
          </select>
        </div>

        {/* Env toggles */}
        <div className="grid grid-cols-2 gap-3">
          <label className={cn(
            'flex items-center gap-3 p-3 rounded-lg border cursor-pointer select-none',
            'border-zinc-700 bg-zinc-900 hover:border-emerald-700/50 transition-colors'
          )}>
            <input type="checkbox" {...register('enable_in_dev')} className="accent-emerald-500" />
            <span className="text-sm text-zinc-300">Enable in Dev</span>
          </label>
          <label className={cn(
            'flex items-center gap-3 p-3 rounded-lg border cursor-pointer select-none transition-colors',
            enableInProd
              ? 'border-rose-700/50 bg-rose-900/10'
              : 'border-zinc-700 bg-zinc-900 hover:border-rose-700/40'
          )}>
            <input type="checkbox" {...register('enable_in_prod')} className="accent-rose-500" />
            <span className="text-sm text-zinc-300">Enable in Prod</span>
          </label>
        </div>

        {/* confirm_production guard */}
        {enableInProd && (
          <label className="flex items-start gap-3 p-3 rounded-lg border border-rose-700/50 bg-rose-900/10 cursor-pointer select-none">
            <input type="checkbox" {...register('confirm_production')} className="accent-rose-500 mt-0.5 shrink-0" />
            <span className="text-sm text-rose-300">
              I confirm this flag should be <strong>enabled in production</strong>.
              I understand this is a production-affecting write that cannot be undone automatically.
            </span>
          </label>
        )}

        {error && (
          <div className="text-rose-400 text-sm bg-rose-900/20 border border-rose-700/40 rounded-lg px-3 py-2">
            {error}
          </div>
        )}

        <div className="flex gap-3 pt-1">
          <button
            type="submit"
            disabled={loading}
            className={cn(
              'flex-1 flex items-center justify-center gap-2 py-2.5 px-4 rounded-lg font-semibold text-sm transition-colors',
              'bg-emerald-600 hover:bg-emerald-500 text-white',
              loading && 'opacity-60 cursor-not-allowed'
            )}
          >
            <ShieldCheck size={16} />
            {loading ? 'Executing…' : 'Approve & Execute'}
          </button>
          <button
            type="button"
            onClick={handleReject}
            disabled={loading}
            className={cn(
              'flex items-center gap-2 py-2.5 px-4 rounded-lg font-semibold text-sm transition-colors',
              'bg-zinc-800 hover:bg-zinc-700 text-zinc-300 border border-zinc-700',
              loading && 'opacity-60 cursor-not-allowed'
            )}
          >
            <ShieldX size={16} />
            Reject
          </button>
        </div>
      </form>
    </div>
  )
}

