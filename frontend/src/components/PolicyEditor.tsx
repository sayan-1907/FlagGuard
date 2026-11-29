import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Settings, Lock, AlertTriangle } from 'lucide-react'
import { getPolicy, putPolicy } from '../api/client'
import type { PolicyUpdateRequest, SignalCategory } from '../types'
import { cn } from '../lib/utils'

const WEIGHT_KEYS: SignalCategory[] = [
  'auth', 'payment_pricing', 'db_migration', 'db_query',
  'api_contract', 'critical_ui', 'config_secrets', 'other',
]

const WEIGHT_LABELS: Record<SignalCategory, string> = {
  auth: 'Auth/AuthZ',
  payment_pricing: 'Payment/Pricing',
  db_migration: 'DB Migration',
  db_query: 'DB Query',
  api_contract: 'API Contract',
  critical_ui: 'Critical UI',
  config_secrets: 'Config/Secrets',
  other: 'Other',
}

export function PolicyEditor() {
  const [editing, setEditing] = useState(false)
  const [localPolicy, setLocalPolicy] = useState<PolicyUpdateRequest>({})
  const [error, setError] = useState<string | null>(null)
  const qc = useQueryClient()

  const { data: policy, isLoading } = useQuery({
    queryKey: ['policy'],
    queryFn: getPolicy,
  })

  const mutation = useMutation({
    mutationFn: (data: PolicyUpdateRequest) => putPolicy(data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['policy'] })
      setEditing(false)
      setError(null)
    },
    onError: (e: Error) => setError(e.message),
  })

  const startEdit = () => {
    if (policy) {
      setLocalPolicy({
        min_score: policy.min_score,
        low_threshold: policy.low_threshold,
        high_threshold: policy.high_threshold,
        category_weights: { ...policy.category_weights },
      })
    }
    setEditing(true)
  }

  const setWeight = (key: SignalCategory, val: number) => {
    setLocalPolicy(prev => ({
      ...prev,
      category_weights: { ...(prev.category_weights ?? {}), [key]: val },
    }))
  }

  if (isLoading) {
    return <div className="text-zinc-500 text-sm animate-pulse">Loading policy…</div>
  }
  if (!policy) return null

  return (
    <div className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-5 space-y-4">
      <div className="flex items-center justify-between">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-zinc-200">
          <Settings size={15} className="text-zinc-400" />
          Scoring Policy
        </h3>
        {!editing && (
          <button
            onClick={startEdit}
            className="text-xs text-zinc-400 hover:text-zinc-200 border border-zinc-700 hover:border-zinc-600 rounded px-2.5 py-1 transition-colors"
          >
            Edit
          </button>
        )}
      </div>

      {/* Prod lock always shown */}
      <div className="flex items-center gap-2 text-xs text-zinc-500 bg-zinc-950 rounded px-3 py-2 border border-zinc-800">
        <Lock size={11} className="text-rose-400" />
        Production lock: <span className="text-rose-400 font-semibold ml-1">ALWAYS ON</span>
        <span className="ml-1">(server-enforced, cannot be disabled)</span>
      </div>

      {!editing ? (
        <div className="space-y-3 text-sm">
          <div className="grid grid-cols-3 gap-3">
            <Stat label="Min score for flag" value={policy.min_score} />
            <Stat label="LOW threshold" value={`< ${policy.low_threshold}`} />
            <Stat label="HIGH threshold" value={`≥ ${policy.high_threshold}`} />
          </div>
          <div className="space-y-1">
            <p className="text-xs text-zinc-500 uppercase tracking-wider">Category weights</p>
            <div className="grid grid-cols-2 gap-x-6 gap-y-1">
              {WEIGHT_KEYS.map(k => (
                <div key={k} className="flex justify-between text-xs">
                  <span className="text-zinc-400">{WEIGHT_LABELS[k]}</span>
                  <span className="text-zinc-200 font-mono">
                    {(policy.category_weights[k] ?? 0.2).toFixed(2)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-3 gap-3">
            <NumberField
              label="Min score for flag"
              value={localPolicy.min_score ?? policy.min_score}
              onChange={v => setLocalPolicy(p => ({ ...p, min_score: v }))}
              min={0} max={100}
            />
            <NumberField
              label="LOW threshold (< X)"
              value={localPolicy.low_threshold ?? policy.low_threshold}
              onChange={v => setLocalPolicy(p => ({ ...p, low_threshold: v }))}
              min={0} max={100}
            />
            <NumberField
              label="HIGH threshold (≥ X)"
              value={localPolicy.high_threshold ?? policy.high_threshold}
              onChange={v => setLocalPolicy(p => ({ ...p, high_threshold: v }))}
              min={0} max={100}
            />
          </div>

          <div className="space-y-2">
            <p className="text-xs text-zinc-500 uppercase tracking-wider">Category weights (0–1)</p>
            {WEIGHT_KEYS.map(k => (
              <div key={k} className="flex items-center gap-3">
                <span className="w-36 text-xs text-zinc-400 shrink-0">{WEIGHT_LABELS[k]}</span>
                <input
                  type="range" min={0} max={1} step={0.05}
                  value={localPolicy.category_weights?.[k] ?? policy.category_weights[k] ?? 0.5}
                  onChange={e => setWeight(k, parseFloat(e.target.value))}
                  className="flex-1 accent-emerald-500"
                />
                <span className="text-xs font-mono text-zinc-200 w-10 text-right">
                  {(localPolicy.category_weights?.[k] ?? policy.category_weights[k] ?? 0.2).toFixed(2)}
                </span>
              </div>
            ))}
          </div>

          {error && (
            <div className="flex items-center gap-2 text-xs text-rose-400 bg-rose-900/20 rounded px-3 py-2 border border-rose-700/40">
              <AlertTriangle size={12} />
              {error}
            </div>
          )}

          <div className="flex gap-2">
            <button
              onClick={() => mutation.mutate(localPolicy)}
              disabled={mutation.isPending}
              className={cn(
                'flex-1 py-2 rounded-lg text-sm font-semibold text-white bg-emerald-600 hover:bg-emerald-500 transition-colors',
                mutation.isPending && 'opacity-60 cursor-not-allowed'
              )}
            >
              {mutation.isPending ? 'Saving…' : 'Save Policy'}
            </button>
            <button
              onClick={() => setEditing(false)}
              className="px-4 py-2 rounded-lg text-sm text-zinc-400 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 transition-colors"
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="bg-zinc-950 rounded-lg px-3 py-2 border border-zinc-800">
      <p className="text-xs text-zinc-500">{label}</p>
      <p className="text-sm font-mono text-zinc-200 mt-0.5">{value}</p>
    </div>
  )
}

function NumberField({ label, value, onChange, min, max }: {
  label: string; value: number; onChange: (v: number) => void; min: number; max: number
}) {
  return (
    <div className="space-y-1">
      <label className="text-xs text-zinc-500">{label}</label>
      <input
        type="number" min={min} max={max} value={value}
        onChange={e => onChange(Number(e.target.value))}
        className="w-full bg-zinc-900 border border-zinc-700 rounded px-2.5 py-1.5 text-sm font-mono text-zinc-100 focus:outline-none focus:border-emerald-500"
      />
    </div>
  )
}
