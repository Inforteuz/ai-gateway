import { useSeen } from '../motion.js'

/** A bare trend line for a stat card: no axis, the last day marked. The card's figure and note
 *  carry the numbers; `label` says in words what the line shows. */
export default function Spark({ values, label }) {
  const seen = useSeen()
  if (!values || values.length < 3 || !values.some((v) => v > 0)) return null
  const W = 96, H = 32, P = 3
  const top = Math.max(...values)
  const x = (i) => P + (i * (W - 2 * P)) / (values.length - 1)
  const y = (v) => H - P - (v / top) * (H - 2 * P)
  const line = values.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join('')
  const last = values.length - 1
  return (
    <svg ref={seen} className="spark" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={label}>
      <title>{label}</title>
      <g className="trend-draw">
        <path className="spark__area" d={`${line}L${x(last)},${H}L${x(0)},${H}Z`} />
        <path className="spark__line" d={line} />
      </g>
      <circle className="spark__dot" cx={x(last)} cy={y(values[last])} r="2.6" />
    </svg>
  )
}
