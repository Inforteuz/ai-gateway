import { translateText as tr } from '../i18n/index.jsx'
import { useLayoutEffect, useRef, useState } from 'react'
import { fmtDay, fmtInt, fmtSom } from '../format.js'
import { useT } from '../i18n/index.jsx'
import { useSeen } from '../motion.js'

/** `items`: [{date, cost, requests, prompt_tokens, completion_tokens}] */
const pick = (d, metric) => (metric === 'tokens' ? (d.prompt_tokens || 0) + (d.completion_tokens || 0) : d[metric] || 0)

/** A readable "round" upper bound and ~4 tick steps. */
export function scale(max) {
  if (max <= 0) return { top: 1, ticks: [0, 1] }
  const pow = 10 ** Math.floor(Math.log10(max))
  const step = [1, 2, 2.5, 5, 10].find((s) => s * pow >= max / 4) * pow
  const top = Math.ceil(max / step) * step
  const ticks = []
  for (let v = 0; v <= top + 1e-9; v += step) ticks.push(v)
  return { top, ticks }
}

/**
 * The chart's own width in CSS pixels. The SVG is drawn at exactly this size, so its
 * text stays at the stylesheet's pixel size instead of growing with a wide card.
 */
export function useChartWidth(fallback = 720) {
  const ref = useRef(null)
  const [width, setWidth] = useState(fallback)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return undefined
    const read = () => { const w = Math.round(el.clientWidth); if (w > 0) setWidth(w) }
    read()
    if (typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(read)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, width]
}

// Axis text is 11px (styles.css `.chart text`); a character there is at most ~6.5px wide.
const DIGIT_PX = 6.5
const GAP = 10

/**
 * Date labels under a chart: every n-th day, spaced so neighbours never touch, plus the
 * last day, which ends at the plot's right edge when centring it would hang past it.
 * `xOf(i)` is the centre of day i.
 */
export function dateLabels(items, xOf, right) {
  const n = items.length
  if (!n) return []
  const texts = items.map((it) => fmtDay(it.date))
  const width = (i) => texts[i].length * DIGIT_PX
  const widest = Math.max(...texts.map((_, i) => width(i)))
  const pitch = n > 1 ? Math.abs(xOf(1) - xOf(0)) : widest
  const every = Math.max(1, Math.ceil((widest + 12) / pitch))
  const place = (i, alignEnd) => (alignEnd
    ? { i, text: texts[i], x: right, anchor: 'end', l: right - width(i), r: right }
    : { i, text: texts[i], x: xOf(i), anchor: 'middle', l: xOf(i) - width(i) / 2, r: xOf(i) + width(i) / 2 })
  const last = place(n - 1, xOf(n - 1) + width(n - 1) / 2 > right)
  const out = []
  for (let i = 0; i < n - 1; i += every) {
    const lab = place(i, false)
    if (lab.r + 12 <= last.l) out.push(lab)
  }
  return [...out, last]
}

/** Daily usage chart — the bar chart from the mockup. */
export default function BarChart({ items, metric = 'cost' }) {
  const t = useT()
  const [hot, setHot] = useState(null)
  const [ref, W] = useChartWidth()
  const seen = useSeen()
  const H = W < 480 ? 200 : 240
  const vals = items.map((d) => pick(d, metric))
  const { top, ticks } = scale(Math.max(...vals, 0))
  const tickText = (v) => tr(metric === 'cost' ? fmtInt(v / 1_000_000) : fmtInt(v))
  // The left margin fits the widest tick label, so it never runs past the card's edge.
  const labelW = Math.max(...ticks.map((v) => tickText(v).length)) * DIGIT_PX
  const pad = { l: Math.ceil(labelW + GAP), r: 4, t: 10, b: 26 }
  const plotW = Math.max(W - pad.l - pad.r, 1)
  const plotH = H - pad.t - pad.b
  const bw = plotW / Math.max(items.length, 1)
  const barW = Math.min(Math.max(bw * 0.6, 3), 28)
  const cur = hot ?? items.length - 1
  const d = items[cur]
  const label = (x) => (metric === 'cost' ? fmtSom(x) : metric === 'tokens' ? t('chart.tokens', { n: fmtInt(x) }) : t('chart.requests', { n: fmtInt(x) }))

  return (
    <div className="chart" ref={ref}>
      <svg ref={seen} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={t('chart.aria')} onMouseLeave={() => setHot(null)}>
        {ticks.map((v) => {
          const y = pad.t + plotH - (v / top) * plotH
          return (
            <g key={v}>
              <line className="grid" x1={pad.l} x2={W - pad.r} y1={y} y2={y} />
              <text x={pad.l - GAP} y={y} dominantBaseline="middle" textAnchor="end">{tickText(v)}</text>
            </g>
          )
        })}
        {items.map((it, i) => {
          const v = pick(it, metric)
          const h = Math.max((v / top) * plotH, v === 0 ? 1.5 : 2)
          return (
            <g key={it.date} onMouseEnter={() => setHot(i)} onFocus={() => setHot(i)} tabIndex={0}
               aria-label={`${fmtDay(it.date)}: ${label(v)}`}>
              <rect x={pad.l + i * bw} y={pad.t} width={bw} height={plotH} fill="transparent" />
              <rect className={`bar ${v === 0 ? 'bar--zero' : ''} ${i === cur ? 'is-hot' : ''}`}
                    x={pad.l + i * bw + (bw - barW) / 2} width={barW} rx="3"
                    y={pad.t + plotH - h} height={h} style={{ '--i': i }} />
            </g>
          )
        })}
        {dateLabels(items, (i) => pad.l + i * bw + bw / 2, W - pad.r).map((l) => (
          <text key={l.i} className="xlab" x={l.x} y={H - 8} textAnchor={l.anchor}>{l.text}</text>
        ))}
      </svg>
      {d && <div className="chart-tip" aria-live="polite"><b>{fmtDay(d.date)}</b>: {label(pick(d, metric))}{tr(metric === 'cost' ? `, ${t('chart.requests', { n: fmtInt(d.requests) })}` : '')}</div>}
    </div>
  )
}
