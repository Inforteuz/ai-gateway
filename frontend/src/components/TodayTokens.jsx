import { useId } from 'react'
import { fmtInt, fmtNumber } from '../format.js'
import { translateText as tr, useT } from '../i18n/index.jsx'

export default function TodayTokens({ day }) {
  const t = useT()
  const title = useId()
  if (!day) return null

  const measured = day.prompt_cache_measured_input_tokens || 0
  const reads = day.prompt_cache_read_tokens || 0
  const writes = day.prompt_cache_write_tokens || 0
  const writesReported = day.prompt_cache_write_reports > 0
  const total = day.prompt_tokens + day.completion_tokens

  return (
    <section className="panel block token-today" aria-labelledby={title}>
      <div className="panel-head"><h2 id={title}>{t('dash.tokensToday')}</h2></div>
      <div className="metric-grid metric-grid--4">
        <div className="metric">
          <span className="label">{t('usage.totalTokens')}</span>
          <b>{fmtInt(total)}</b>
          <span className="trend">{t('dash.tokenBreakdown', {
            input: fmtInt(day.prompt_tokens), output: fmtInt(day.completion_tokens),
          })}</span>
        </div>
        <div className="metric">
          <span className="label">{t('promptCache.read')}</span>
          <b>{measured ? fmtInt(reads) : '—'}</b>
          <span className="trend">{measured
            ? t('promptCache.measuredShare', { share: fmtNumber(100 * reads / measured, 1), n: fmtInt(measured) })
            : t('promptCache.unreported')}</span>
        </div>
        <div className="metric">
          <span className="label">{t('promptCache.write')}</span>
          <b>{writesReported ? fmtInt(writes) : '—'}</b>
          {!writesReported && <span className="trend">{t('promptCache.unreported')}</span>}
        </div>
        <div className="metric">
          <span className="label">{tr('Javob yozish tezligi')}</span>
          <b>{day.writing_speed ? <>{fmtInt(day.writing_speed)}<small>{` ${tr('token/s')}`}</small></> : '—'}</b>
          <span className="trend">{tr('bugungi chat javoblari medianasi')}</span>
        </div>
      </div>
    </section>
  )
}
