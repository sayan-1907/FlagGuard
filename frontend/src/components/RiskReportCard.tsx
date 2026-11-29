import { useState } from 'react'
import { ChevronDown, ChevronUp, ExternalLink, FileCode } from 'lucide-react'
import type { SignalSchema } from '../types'
import { cn, categoryLabel, categoryColor } from '../lib/utils'

interface Props {
  signals: SignalSchema[]
  repoFullName?: string
  headSha?: string
}

function severityBar(severity: number) {
  const pct = (severity / 5) * 100
  const color = severity >= 4 ? 'bg-rose-500' : severity >= 3 ? 'bg-amber-500' : 'bg-emerald-500'
  return (
    <div className="flex items-center gap-1.5 w-24">
      <div className="flex-1 h-1.5 rounded-full bg-zinc-800">
        <div className={cn('h-full rounded-full', color)} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs tabular-nums text-zinc-400 w-5">{severity}/5</span>
    </div>
  )
}

function confidencePill(confidence: number) {
  const pct = Math.round(confidence * 100)
  const color = pct >= 80 ? 'text-emerald-400' : pct >= 50 ? 'text-amber-400' : 'text-zinc-400'
  return <span className={cn('text-xs font-mono', color)}>{pct}%</span>
}

export function RiskReportCard({ signals, repoFullName, headSha }: Props) {
  const [expanded, setExpanded] = useState<number | null>(null)

  if (signals.length === 0) {
    return (
      <p className="text-sm text-zinc-500 italic">No signals detected.</p>
    )
  }

  const githubUrl = (s: SignalSchema) => {
    if (!repoFullName || !headSha) return null
    return `https://github.com/${repoFullName}/blob/${headSha}/${s.file}#L${s.line_start}-L${s.line_end}`
  }

  return (
    <div className="space-y-2">
      {signals.map((s, i) => {
        const isOpen = expanded === i
        const catClass = categoryColor(s.category)
        const url = githubUrl(s)
        return (
          <div key={i} className="rounded-lg border border-zinc-800 bg-zinc-900/50 overflow-hidden">
            <button
              onClick={() => setExpanded(isOpen ? null : i)}
              className="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-zinc-800/40 transition-colors"
            >
              <span className={cn('shrink-0 text-xs font-semibold px-2 py-0.5 rounded', catClass)}>
                {categoryLabel(s.category)}
              </span>
              <span className="flex-1 font-mono text-sm text-zinc-200 truncate">
                <FileCode size={12} className="inline mr-1 text-zinc-500" />
                {s.file}
                <span className="text-zinc-500 ml-1">:{s.line_start}–{s.line_end}</span>
              </span>
              <span className="shrink-0">{severityBar(s.severity)}</span>
              <span className="shrink-0">{confidencePill(s.confidence)}</span>
              {isOpen
                ? <ChevronUp size={14} className="shrink-0 text-zinc-500" />
                : <ChevronDown size={14} className="shrink-0 text-zinc-500" />}
            </button>
            {isOpen && (
              <div className="px-4 pb-4 pt-1 space-y-2 border-t border-zinc-800">
                <p className="text-sm text-zinc-300">{s.evidence}</p>
                {url && (
                  <a
                    href={url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 text-xs text-blue-400 hover:text-blue-300"
                  >
                    <ExternalLink size={11} /> View on GitHub
                  </a>
                )}
              </div>
            )}
          </div>
        )
      })}
    </div>
  )
}

