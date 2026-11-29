import { clsx, type ClassValue } from 'clsx'
import { twMerge } from 'tailwind-merge'
import type { ProposalStatus, RiskTier, SignalCategory } from '../types'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function tierColor(tier: RiskTier | undefined): string {
  switch (tier) {
    case 'HIGH': return 'text-rose-400'
    case 'MEDIUM': return 'text-amber-400'
    case 'LOW': return 'text-emerald-400'
    default: return 'text-zinc-400'
  }
}

export function tierBg(tier: RiskTier | undefined): string {
  switch (tier) {
    case 'HIGH': return 'bg-risk-high'
    case 'MEDIUM': return 'bg-risk-medium'
    case 'LOW': return 'bg-risk-low'
    default: return 'bg-zinc-800/50 border border-zinc-700'
  }
}

export function statusColor(status: ProposalStatus): string {
  switch (status) {
    case 'SAFE_NO_ACTION': return 'text-emerald-400'
    case 'PENDING_APPROVAL': return 'text-amber-400'
    case 'EXECUTING': return 'text-blue-400'
    case 'EXECUTED': return 'text-emerald-300'
    case 'PARTIAL_FAILURE': return 'text-orange-400'
    case 'FAILED_ANALYSIS':
    case 'STALE': return 'text-rose-400'
    case 'REJECTED': return 'text-zinc-400'
    case 'ROLLED_BACK': return 'text-purple-400'
    case 'ANALYZING': return 'text-blue-300'
    default: return 'text-zinc-400'
  }
}

export function statusDot(status: ProposalStatus): string {
  switch (status) {
    case 'SAFE_NO_ACTION': return 'bg-emerald-400'
    case 'PENDING_APPROVAL': return 'bg-amber-400 animate-pulse'
    case 'EXECUTING': return 'bg-blue-400 animate-pulse'
    case 'EXECUTED': return 'bg-emerald-300'
    case 'PARTIAL_FAILURE': return 'bg-orange-400'
    case 'FAILED_ANALYSIS':
    case 'STALE': return 'bg-rose-400'
    case 'REJECTED': return 'bg-zinc-500'
    case 'ROLLED_BACK': return 'bg-purple-400'
    case 'ANALYZING': return 'bg-blue-300 animate-pulse'
    default: return 'bg-zinc-500'
  }
}

export function categoryLabel(cat: SignalCategory): string {
  const map: Record<SignalCategory, string> = {
    auth: 'Auth/AuthZ',
    payment_pricing: 'Payment/Pricing',
    db_query: 'DB Query',
    db_migration: 'DB Migration',
    api_contract: 'API Contract',
    critical_ui: 'Critical UI',
    config_secrets: 'Config/Secrets',
    other: 'Other',
  }
  return map[cat] ?? cat
}

export function categoryColor(cat: SignalCategory): string {
  switch (cat) {
    case 'auth': return 'text-rose-300 bg-rose-900/20'
    case 'payment_pricing': return 'text-amber-300 bg-amber-900/20'
    case 'db_migration': return 'text-rose-300 bg-rose-900/20'
    case 'db_query': return 'text-orange-300 bg-orange-900/20'
    case 'api_contract': return 'text-blue-300 bg-blue-900/20'
    case 'critical_ui': return 'text-purple-300 bg-purple-900/20'
    case 'config_secrets': return 'text-pink-300 bg-pink-900/20'
    case 'other': return 'text-zinc-300 bg-zinc-800/40'
  }
}

export function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime()
  const s = Math.floor(diff / 1000)
  if (s < 60) return `${s}s ago`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ago`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h ago`
  return new Date(iso).toLocaleDateString()
}

export function shortSha(sha?: string): string {
  return sha ? sha.slice(0, 7) : '—'
}

