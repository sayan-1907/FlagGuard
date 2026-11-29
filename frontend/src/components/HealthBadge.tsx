import { useEffect, useState } from 'react'
import { getHealth } from '../api/client'
import type { HealthSchema } from '../types'
import { cn } from '../lib/utils'

function dot(ok: boolean | undefined) {
  if (ok === true) return 'bg-emerald-400'
  if (ok === false) return 'bg-rose-400'
  return 'bg-zinc-600'
}

export function HealthBadge({ deep = false }: { deep?: boolean }) {
  const [health, setHealth] = useState<HealthSchema | null>(null)
  const [err, setErr] = useState(false)

  useEffect(() => {
    let alive = true
    getHealth(deep)
      .then(h => { if (alive) setHealth(h) })
      .catch(() => { if (alive) setErr(true) })
    return () => { alive = false }
  }, [deep])

  if (err) {
    return (
      <span className="inline-flex items-center gap-1.5 text-xs text-rose-400">
        <span className="h-2 w-2 rounded-full bg-rose-500" />
        Backend unreachable
      </span>
    )
  }
  if (!health) {
    return (
      <span className="inline-flex items-center gap-1.5 text-xs text-zinc-500">
        <span className="h-2 w-2 rounded-full bg-zinc-600 animate-pulse" />
        Connecting…
      </span>
    )
  }

  const overall = health.status === 'ok' ? 'bg-emerald-400' :
    health.status === 'degraded' ? 'bg-amber-400' : 'bg-rose-500'

  return (
    <div className="space-y-1.5 text-xs">
      <div className="flex items-center gap-2">
        <span className={cn('inline-flex items-center gap-1.5', health.status === 'ok' ? 'text-emerald-400' : 'text-amber-400')}>
          <span className={cn('h-2 w-2 rounded-full', overall)} />
          FlagGuard v{health.version}
        </span>
      </div>
      <div className="text-[11px] text-zinc-500 truncate">
        {health.llm_provider}/{health.llm_model}
      </div>
      {deep && health.deep && (
        <div className="flex flex-wrap gap-2 pt-0.5">
          {(['github', 'flagsmith', 'llm'] as const).map(k => (
            <span key={k} className="inline-flex items-center gap-1 text-zinc-400">
              <span className={cn('h-1.5 w-1.5 rounded-full', dot(health.deep?.[k]?.ok))} />
              {k === 'llm' ? 'LLM' : k === 'github' ? 'GitHub' : 'Flagsmith'}
            </span>
          ))}
        </div>
      )}
    </div>
  )
}
