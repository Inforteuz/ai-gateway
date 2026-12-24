import { translateText as tr, useLang as useLocaleRefresh, useT } from '../i18n/index.jsx'
import { useState } from 'react'
import { useSeen } from '../motion.js'

// Benchmark results (data: /portal/benchmark). The catalog holds ~40 models, so one bar per
// model no longer fits: the names ran into each other and "100" was cut to "00" inside thin
// bars. Both views are now HTML that grows downward instead of squeezing sideways:
//   * OverallChart: one row per score level, with the models that reached it as chips;
//   * CategoryChart: a table, a row per model and a column per area, each cell solved or not.
// Area names are server data in Uzbek; tr() gives the reader's language where a key exists.

// Kept for callers that colour series by area: fixed order, never rotated.
const SERIES = [
  { light: '#2a78d6', dark: '#3987e5' },  // blue
  { light: '#eb6834', dark: '#d95926' },  // orange
  { light: '#1baf7a', dark: '#199e70' },  // teal
  { light: '#eda100', dark: '#c98500' },  // yellow
  { light: '#e87ba4', dark: '#d55181' },  // pink
  { light: '#008300', dark: '#008300' },  // green
]

const COLLAPSED_ROWS = 12
const nameOf = (m) => m.display_name || m.id
const byScore = (a, b) => b.ratio - a.ratio || nameOf(a).localeCompare(nameOf(b))
const pct = (r) => `${Math.round(r * 100)}%`
const level = (r) => (r >= 0.999 ? 'is-ok' : r >= 0.5 ? 'is-warn' : 'is-bad')

/** Overall score: models that reached the same score share one row, best first. */
export function OverallChart({ items, highlight }) {
  useLocaleRefresh()
  const t = useT()
  const seen = useSeen()
  if (!items?.length) return null
  const rows = []
  for (const m of [...items].sort(byScore)) {
    const key = `${m.correct}/${m.total}`
    const last = rows[rows.length - 1]
    if (last && last.key === key) last.models.push(m)
    else rows.push({ key, ratio: m.ratio, models: [m] })
  }
  return (
    <figure ref={seen} className="bench-levels" aria-label={t('bench.overallAria')}>
      {rows.map((r) => (
        <div key={r.key} className="bench-level">
          <div className="bench-level__score">
            <b className={level(r.ratio)}>{pct(r.ratio)}</b>
            <span>{r.key}</span>
          </div>
          <div className="bench-level__body">
            <div className="bench-level__bar" aria-hidden="true">
              <i className={level(r.ratio)} style={{ width: `${Math.max(2, r.ratio * 100)}%` }} />
            </div>
            <ul className="bench-chips">
              {r.models.map((m) => (
                <li key={m.id} className={m.id === highlight ? 'is-on' : ''}>{nameOf(m)}</li>
              ))}
            </ul>
          </div>
        </div>
      ))}
      <figcaption className="muted small">{t('bench.overallCaption')}</figcaption>
    </figure>
  )
}

function Cell({ sc }) {
  if (!sc) return <td className="bench-cell is-none">—</td>
  const full = sc.correct === sc.total
  const none = sc.correct === 0
  const label = full ? tr('Yechdi') : none ? tr('Yechmadi') : `${sc.correct}/${sc.total}`
  return (
    <td className={`bench-cell ${full ? 'is-ok' : none ? 'is-bad' : 'is-warn'}`} title={`${sc.correct}/${sc.total}`}>
      <span aria-hidden="true">{full ? '✓' : none ? '✗' : `${sc.correct}/${sc.total}`}</span>
      <span className="sr-only">{label}</span>
    </td>
  )
}

/** Per-area results: a row per model, a column per area. Long lists start folded. */
export function CategoryChart({ items, categories, highlight }) {
  useLocaleRefresh()
  const t = useT()
  const [all, setAll] = useState(false)
  if (!items?.length || !categories?.length) return null
  const sorted = [...items].sort(byScore)
  const folded = !all && sorted.length > COLLAPSED_ROWS + 2
  const shown = folded
    ? sorted.filter((m, i) => i < COLLAPSED_ROWS || m.id === highlight)
    : sorted
  return (
    <figure className="bench-table" aria-label={t('bench.categoryAria')}>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th scope="col">{tr('Model')}</th>
              {categories.map((k) => <th key={k} scope="col" className="bench-cell">{tr(k)}</th>)}
              <th scope="col" className="bench-cell">{tr('Jami')}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((m) => (
              <tr key={m.id} className={m.id === highlight ? 'is-on' : ''}>
                <th scope="row">{nameOf(m)}</th>
                {categories.map((k) => <Cell key={k} sc={m.scores?.[k]} />)}
                <td className="bench-cell bench-total"><b className={level(m.ratio)}>{pct(m.ratio)}</b></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {sorted.length > COLLAPSED_ROWS + 2 && (
        <button type="button" className="btn btn--small bench-more" onClick={() => setAll((v) => !v)} aria-expanded={all}>
          {all ? tr("Yig'ish") : tr('Hammasini ko‘rsatish ({v0})', { v0: sorted.length })}
        </button>
      )}
      <figcaption className="muted small">{t('bench.categoryCaption')}</figcaption>
    </figure>
  )
}

export { SERIES }
