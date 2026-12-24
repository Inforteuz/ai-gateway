import { useSeen } from '../motion.js'
import { GAUGE_DAYS, runwayLevel } from '../runway.js'

/** Fuel gauge for the balance: one notch per day it lasts at the current pace, up to thirty. */
export default function Runway({ days, label }) {
  const seen = useSeen()
  const lit = Math.min(days, GAUGE_DAYS)
  return (
    <span ref={seen} className={`runway ${runwayLevel(days)}`} role="img" aria-label={label} title={label}>
      {Array.from({ length: GAUGE_DAYS }, (_, i) => <i key={i} className={i < lit ? 'is-lit' : ''} style={{ '--i': i }} />)}
    </span>
  )
}
