import { useEffect, useRef, useState } from 'react'
import { openTraceStream } from '../api/client'
import type { TraceEventSchema } from '../types'
import { cn } from '../lib/utils'

interface Props {
  proposalId: string
  active: boolean
  streaming?: boolean
}

export function TraceStream({ proposalId, active, streaming = false }: Props) {
  const [events, setEvents] = useState<TraceEventSchema[]>([])
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    setEvents([])
  }, [proposalId])

  useEffect(() => {
    if (!active) return
    const es = openTraceStream(proposalId)
    es.onmessage = (e) => {
      if (e.data === '[DONE]') {
        es.close()
        return
      }
      try {
        const ev: TraceEventSchema = JSON.parse(e.data)
        setEvents(prev => {
          if (prev.some(x => x.id === ev.id)) return prev
          return [...prev, ev]
        })
      } catch {
        // ignore keepalive / non-JSON lines
      }
    }
    es.onerror = () => es.close()
    return () => es.close()
  }, [proposalId, active])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [events.length])

  return (
    <div className="rounded-lg border border-zinc-800 bg-zinc-900/60 overflow-hidden">
      <div className="px-3 py-2 border-b border-zinc-800 flex items-center gap-2 text-xs text-zinc-500 font-mono">
        <span className={cn(
          'h-1.5 w-1.5 rounded-full',
          streaming ? 'bg-blue-400 animate-pulse' : 'bg-emerald-500'
        )} />
        Trace Log — {events.length} event{events.length !== 1 ? 's' : ''}
      </div>
      <div className="max-h-80 overflow-y-auto px-3 py-2 space-y-1 font-mono text-xs">
        {events.length === 0 && (
          <span className="text-zinc-600 italic">Waiting for trace events…</span>
        )}
        {events.map(ev => (
          <div key={ev.id} className="flex gap-2 items-baseline">
            <span className="shrink-0 text-zinc-600 w-20 tabular-nums">
              {ev.created_at ? new Date(ev.created_at).toLocaleTimeString() : '—'}
            </span>
            <span className={cn('shrink-0 w-12',
              ev.status === 'ok' ? 'text-emerald-400' :
              ev.status === 'error' ? 'text-rose-400' : 'text-amber-300'
            )}>
              {ev.status.toUpperCase()}
            </span>
            <span className="text-zinc-300 font-semibold shrink-0">{ev.tool_name}</span>
            <span className="text-zinc-500 truncate flex-1">
              {ev.payload_summary || ev.error || ''}
            </span>
            {ev.latency_ms != null && (
              <span className="shrink-0 text-zinc-600 tabular-nums">{ev.latency_ms}ms</span>
            )}
          </div>
        ))}
        <div ref={bottomRef} />
      </div>
    </div>
  )
}
