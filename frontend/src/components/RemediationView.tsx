import type { RemediationSchema } from '../types'
import { cn } from '../lib/utils'
import { Flag, ArrowRight, Info, AlertTriangle } from 'lucide-react'

interface Props {
  remediation: RemediationSchema
  sdkWarning?: string | null
}

export function RemediationView({ remediation, sdkWarning }: Props) {
  return (
    <div className="space-y-4">
      {/* Flag meta */}
      <div className="rounded-lg border border-zinc-800 bg-zinc-900/50 p-4 space-y-2">
        <div className="flex items-center gap-2 flex-wrap">
          <Flag size={14} className="text-emerald-400" />
          <span className="text-sm font-semibold text-emerald-300 font-mono">{remediation.flag_name}</span>
          <span className={cn(
            'text-xs px-2 py-0.5 rounded font-medium',
            remediation.rollout_mode === 'dark_launch'
              ? 'bg-blue-900/40 text-blue-300 border border-blue-800'
              : 'bg-rose-900/40 text-rose-300 border border-rose-800'
          )}>
            {remediation.rollout_mode}
          </span>
          {remediation.conflict_has_collision && (
            <span className="text-xs px-2 py-0.5 rounded bg-amber-900/30 text-amber-300 border border-amber-700/40">
              {remediation.conflict_reuse_existing
                ? 'reuse existing flag'
                : `collision → ${remediation.conflict_suggested_name ?? 'suffixed'}`}
            </span>
          )}
        </div>
        <p className="text-xs text-zinc-400">{remediation.flag_description}</p>
        <div className="text-xs text-zinc-500 font-mono">
          {remediation.target_file}:{remediation.start_line}–{remediation.end_line}
          <span className="ml-2 text-zinc-600">({remediation.language} / {remediation.framework})</span>
        </div>
      </div>

      {/* SDK warning */}
      {sdkWarning && (
        <div className="flex items-start gap-2 rounded-lg border border-amber-700/40 bg-amber-900/10 px-3 py-2 text-xs text-amber-300">
          <Info size={12} className="shrink-0 mt-0.5" />
          {sdkWarning}
        </div>
      )}

      {/* Validation warnings */}
      {remediation.validation_warnings.length > 0 && (
        <div className="rounded-lg border border-amber-700/40 bg-amber-900/10 px-3 py-2 space-y-1">
          {remediation.validation_warnings.map((w, i) => (
            <div key={i} className="flex items-start gap-2 text-xs text-amber-300">
              <AlertTriangle size={12} className="shrink-0 mt-0.5" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      {/* Imports needed */}
      {remediation.imports_needed.length > 0 && (
        <div className="rounded-lg border border-zinc-800 bg-zinc-950 p-3">
          <p className="text-xs text-zinc-500 mb-2 uppercase tracking-wider">Imports to add</p>
          <pre className="text-xs text-blue-300 font-mono whitespace-pre-wrap">
            {remediation.imports_needed.join('\n')}
          </pre>
        </div>
      )}

      {/* Diff view: original → wrapped */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        <div className="rounded-lg border border-zinc-800 bg-zinc-950 overflow-hidden">
          <div className="px-3 py-1.5 bg-zinc-900 border-b border-zinc-800 text-xs text-zinc-500 flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-rose-500" /> Original
          </div>
          <pre className="text-xs text-zinc-300 font-mono p-3 overflow-x-auto whitespace-pre max-h-80 overflow-y-auto">
            {remediation.original_code}
          </pre>
        </div>
        <div className="rounded-lg border border-emerald-800/50 bg-zinc-950 overflow-hidden">
          <div className="px-3 py-1.5 bg-zinc-900 border-b border-emerald-800/50 text-xs text-zinc-500 flex items-center gap-1.5">
            <span className="h-2 w-2 rounded-full bg-emerald-500" />
            Wrapped
            <ArrowRight size={10} className="text-zinc-600" />
            <span className="text-emerald-400 font-mono">{remediation.flag_name}</span>
          </div>
          <pre className="text-xs text-zinc-300 font-mono p-3 overflow-x-auto whitespace-pre max-h-80 overflow-y-auto">
            {remediation.wrapped_code}
          </pre>
        </div>
      </div>
    </div>
  )
}
