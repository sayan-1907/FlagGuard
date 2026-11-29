import { RadialBarChart, RadialBar, PolarAngleAxis, ResponsiveContainer } from 'recharts'
import type { RiskTier } from '../types'
import { cn, tierColor } from '../lib/utils'

interface Props {
  score: number
  tier: RiskTier
  size?: 'sm' | 'md' | 'lg'
}

const TIER_FILL: Record<RiskTier, string> = {
  LOW: '#34d399',    // emerald-400
  MEDIUM: '#fbbf24', // amber-400
  HIGH: '#fb7185',   // rose-400
}

export function RiskGauge({ score, tier, size = 'md' }: Props) {
  const dim = size === 'sm' ? 80 : size === 'md' ? 120 : 160
  const data = [{ value: score, fill: TIER_FILL[tier] }]

  return (
    <div className={cn('flex flex-col items-center gap-1', size === 'sm' ? 'gap-0' : '')}>
      <div style={{ width: dim, height: dim }} className="relative">
        <ResponsiveContainer width="100%" height="100%">
          <RadialBarChart
            innerRadius="70%"
            outerRadius="100%"
            startAngle={180}
            endAngle={-180}
            data={data}
            barSize={size === 'sm' ? 8 : 12}
          >
            <PolarAngleAxis type="number" domain={[0, 100]} angleAxisId={0} tick={false} />
            <RadialBar
              background={{ fill: '#27272a' }}
              dataKey="value"
              angleAxisId={0}
              cornerRadius={6}
            />
          </RadialBarChart>
        </ResponsiveContainer>
        {/* Centre text */}
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className={cn(
            'font-mono font-bold tabular-nums',
            size === 'sm' ? 'text-lg' : size === 'md' ? 'text-2xl' : 'text-4xl',
            tierColor(tier)
          )}>
            {score}
          </span>
          {size !== 'sm' && (
            <span className="text-zinc-500 text-xs">/100</span>
          )}
        </div>
      </div>
      <span className={cn('text-xs font-semibold tracking-widest uppercase', tierColor(tier))}>
        {tier}
      </span>
    </div>
  )
}

