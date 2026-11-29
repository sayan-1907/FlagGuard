import type { ExecutionStepSchema } from '../types'
import { cn } from '../lib/utils'
import { CheckCircle2, XCircle, Circle, SkipForward, RotateCcw } from 'lucide-react'

function StepIcon({ status }: { status: ExecutionStepSchema['status'] }) {
  switch (status) {
    case 'SUCCESS': return <CheckCircle2 size={14} className="text-emerald-400 shrink-0" />
    case 'FAILED': return <XCircle size={14} className="text-rose-400 shrink-0" />
    case 'SKIPPED': return <SkipForward size={14} className="text-zinc-500 shrink-0" />
    case 'ROLLED_BACK': return <RotateCcw size={14} className="text-purple-400 shrink-0" />
    default: return <Circle size={14} className="text-zinc-600 shrink-0" />
  }
}

export function ExecutionTimeline({ steps }: { steps: ExecutionStepSchema[] }) {
  if (!steps.length) return null
  return (
    <div className="space-y-2">
      {steps.map((step, i) => (
        <div key={step.id ?? i} className="flex items-start gap-3">
          <div className="flex flex-col items-center">
            <StepIcon status={step.status} />
            {i < steps.length - 1 && (
              <div className="w-px flex-1 bg-zinc-800 my-1" style={{ minHeight: 16 }} />
            )}
          </div>
          <div className="flex-1 pb-2">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={cn(
                'text-sm font-medium',
                step.status === 'SUCCESS' ? 'text-emerald-300' :
                step.status === 'FAILED' ? 'text-rose-300' :
                step.status === 'ROLLED_BACK' ? 'text-purple-300' :
                step.status === 'SKIPPED' ? 'text-zinc-500' : 'text-zinc-400'
              )}>
                {step.step_name}
              </span>
              <span className="text-[11px] px-1.5 py-0.5 rounded bg-zinc-900 border border-zinc-800 text-zinc-500">
                attempt #{step.attempt}
              </span>
              <span className="text-xs text-zinc-600">
                {new Date(step.started_at).toLocaleTimeString()}
              </span>
            </div>
            {step.error && (
              <p className="text-xs text-rose-400 mt-0.5">{step.error}</p>
            )}
            {step.result != null && (
              <pre className="mt-1 text-xs text-zinc-500 bg-zinc-900 rounded px-2 py-1 overflow-x-auto max-w-full">
                {JSON.stringify(step.result, null, 2)}
              </pre>
            )}
          </div>
        </div>
      ))}
    </div>
  )
}
