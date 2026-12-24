import { useState } from 'react'
import { translateText as tr, useT } from '../i18n/index.jsx'
import { fmtDay, fmtInt } from '../format.js'
import { useSeen } from '../motion.js'
import { dateLabels, scale, useChartWidth } from './BarChart.jsx'

/**
 * Input, output and measured cache reads per day on one axis. The cache line
 * has gaps on days when upstreams did not report a read counter.
 */
const SERIES = [
  { key: 'prompt_tokens', name: 'Kirish tokenlari', color: 'var(--viz-1)' },
  { key: 'completion_tokens', name: 'Chiqish tokenlari', color: 'var(--viz-2)' },
  { key: 'prompt_cache_read_tokens', color: 'var(--viz-3)', cache: true },
]

const known = (series, day) => !series.cache || day.prompt_cache_measured_input_tokens > 0

export default function TokenTrend({ items }) {
  const t = useT()
  const series = SERIES.filter((s) => items.some((d) => known(s, d)))
  const label = (s) => s.cache ? t('promptCache.read') : tr(s.name)
  const [hot, setHot] = useState(null)
  const [ref, W] = useChartWidth()
  const seen = useSeen()
  const H = W < 480 ? 210 : 260
  const pad = { l: 44, r: 8, t: 10, b: 26 }
  const plotW = W - pad.l - pad.r
  const plotH = H - pad.t - pad.b
  const { top, ticks } = scale(Math.max(0, ...items.flatMap((d) => series.map((s) => d[s.key] || 0))))
  const step = plotW / Math.max(items.length - 1, 1)
  const x = (i) => pad.l + i * step
  const y = (v) => pad.t + plotH - (v / top) * plotH
  const linePath = (s) => items.map((item, i) => {
    if (!known(s, item)) return ''
    return `${i && known(s, items[i - 1]) ? 'L' : 'M'}${x(i)},${y(item[s.key] || 0)}`
  }).join(' ')
  const cur = hot ?? items.length - 1
  const d = items[cur]
  const short = (v) => (v >= 1e6 ? `${fmtInt(Math.round(v / 1e5) / 10)}M` : v >= 1e3 ? `${fmtInt(Math.round(v / 100) / 10)}K` : fmtInt(v))

  const onMove = (e) => {
    const box = e.currentTarget.getBoundingClientRect()
    const px = ((e.clientX - box.left) / box.width) * W
    setHot(Math.min(items.length - 1, Math.max(0, Math.round((px - pad.l) / step))))
  }

  return (
    <section className="panel share-card">
      <div className="panel-head">
        <div className="panel-head__t"><h2>{tr('Tokenlar trendi')}</h2><p>{tr('Kunlik kirish va chiqish tokenlari')}</p></div>
        <div className="trend-legend">
          {series.map((s) => <span key={s.key}><i style={{ background: s.color }} aria-hidden="true" />{label(s)}</span>)}
        </div>
      </div>
      <div className="chart" ref={ref}>
        <svg ref={seen} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={tr('Tokenlar trendi')} onMouseMove={onMove} onMouseLeave={() => setHot(null)}>
          {ticks.map((t) => (
            <g key={t}>
              <line className="grid" x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} />
              <text x={pad.l - 10} y={y(t)} dominantBaseline="middle" textAnchor="end">{short(t)}</text>
            </g>
          ))}
          {d && <line className="trend-cross" x1={x(cur)} x2={x(cur)} y1={pad.t} y2={pad.t + plotH} />}
          <g className="trend-draw">{series.map((s) => <path key={s.key} className="trend-line" stroke={s.color} d={linePath(s)} />)}</g>
          {d && series.filter((s) => known(s, d)).map((s) => <circle key={s.key} className="trend-dot"
            cx={x(cur)} cy={y(d[s.key] || 0)} r="4" fill={s.color} />)}
          {dateLabels(items, x, W - pad.r).map((l) => (
            <text key={l.i} className="xlab" x={l.x} y={H - 8} textAnchor={l.anchor}>{l.text}</text>
          ))}
        </svg>
        {d && <div className="chart-tip" aria-live="polite"><b>{fmtDay(d.date)}</b> · {series.map((s) => (
          `${label(s)} ${known(s, d) ? fmtInt(d[s.key]) : '—'}`
        )).join(' · ')}</div>}
      </div>
    </section>
  )
}
