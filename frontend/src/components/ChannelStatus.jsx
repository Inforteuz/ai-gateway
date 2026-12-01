// Channel status: one card per public model, grouped by brand (owner's call 2026-11-29).
// Data: /portal/status/channels (backend app/channels.py). A card's channels are named by
// letter only; which source stands behind a channel is never shown.
import { useState } from 'react'
import { translateText as tr } from '../i18n/index.jsx'
import { FAMILY_LABELS, FamilyMark, familyGroups } from './Families.jsx'
import { fmtAgo, fmtNumber, fmtPct } from '../format.js'

const STATE_TAG = { up: 'tag--ok', degraded: 'tag--warn', down: 'tag--bad', unknown: '' }
const STATE_TEXT = {
  up: 'Ishlayapti',
  degraded: 'Zaxira orqali',
  down: 'Javob bermayapti',
  unknown: "Ma'lumot yo'q",
}
const MARK_TEXT = { ok: 'ishladi', warn: 'zaxira orqali ishladi', fail: 'javob bermadi', none: "ma'lumot yo'q" }

function fmtMs(ms) {
  if (ms == null) return '—'
  return ms >= 10_000 ? `${fmtNumber(ms / 1000, 0)} ${tr('sek')}` : `${fmtNumber(ms)} ${tr('ms')}`
}

// Red is for a model that is really unreliable: one missed hour out of fifteen (93%) is amber.
// A model that is up through its reserve is not red either: the service answers, so a low figure
// reads as amber ("reserve origin"), whatever its exact value.
function uptimeClass(v, state) {
  if (v == null) return ''
  if (state === 'up') return v >= 98 ? 'is-ok' : v >= 90 ? 'is-warn' : 'is-bad'
  return 'is-warn'
}

function History({ marks, hours }) {
  const now = Math.floor(Date.now() / 3_600_000)
  return (
    <div className="chan-strip" role="img" aria-label={tr("Oxirgi {v0} soat", { v0: hours })}>
      {marks.map((m, i) => {
        const h = now - (marks.length - 1 - i)
        const label = `${new Date(h * 3_600_000).toLocaleString([], { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })}: ${tr(MARK_TEXT[m] || MARK_TEXT.none)}`
        return <i key={i} className={`chan-strip__m is-${m}`} title={label} />
      })}
    </div>
  )
}

function Card({ item, period, hours }) {
  const up = item.uptime?.[String(period)]
  return (
    <article className={`chan-card is-${item.state}`}>
      <header className="chan-card__head">
        <FamilyMark family={item.family} small />
        <div className="chan-card__name">
          <b>{item.display_name}</b>
          <code>{item.id}</code>
        </div>
        <span className={`tag ${STATE_TAG[item.state] || ''}`}>
          <i className="req-dot" aria-hidden="true" />
          {tr(STATE_TEXT[item.state] || STATE_TEXT.unknown)}
        </span>
      </header>
      <div className="chan-card__figs">
        <div>
          <span>{tr('Javob vaqti')}</span>
          <b>{fmtMs(item.latency_ms)}</b>
        </div>
        <div>
          <span>{tr('{v0} kunlik uptime', { v0: period })}</span>
          <b className={uptimeClass(up, item.state)}>{up == null ? '—' : fmtPct(up)}</b>
        </div>
      </div>
      {item.channels?.length > 0 && (
        <ul className="chan-card__channels" aria-label={tr('Kanallar')}>
          {item.channels.map((c) => (
            <li key={c.code} className={`is-${c.state}`} title={`${tr('Kanal {v0}', { v0: c.code })}: ${tr(STATE_TEXT[c.state] || STATE_TEXT.unknown)}`}>
              <i aria-hidden="true" />
              {tr('Kanal {v0}', { v0: c.code })}
              <span>{c.uptime?.[String(period)] == null ? '—' : fmtPct(c.uptime[String(period)])}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="chan-card__hist">
        <div className="chan-card__row">
          <span>{tr('Tarix: {v0} soat', { v0: hours })}</span>
          <span>{item.checked_at ? fmtAgo(item.checked_at) : item.source === 'check' ? tr("Hali tekshirilmagan") : tr("Hali so'rov bo'lmagan")}</span>
        </div>
        <History marks={item.history} hours={hours} />
        <div className="chan-card__row chan-card__row--dim">
          <span>{tr('Avvalroq')}</span>
          <span>{tr('Hozir')}</span>
        </div>
      </div>
      <p className="chan-card__src">
        {item.source === 'check' ? tr('Har soatda tekshiriladi') : tr("Haqiqiy so'rovlar bo'yicha")}
      </p>
    </article>
  )
}

function Group({ family, items, period, hours }) {
  const [open, setOpen] = useState(true)
  const healthy = items.filter((x) => x.state === 'up').length
  const issues = items.filter((x) => x.state === 'down' || x.state === 'degraded').length
  const label = family ? tr(FAMILY_LABELS[family] || family) : tr('Rasm va video')
  return (
    <section className="chan-group">
      <button type="button" className="chan-group__head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <FamilyMark family={family} small />
        <h3>{label}</h3>
        <i className="chan-group__count">{items.length}</i>
        <svg className="chan-group__chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6" /></svg>
        <span className="chan-group__sum">
          <span>{tr('{v0} ta ishlayapti', { v0: healthy })}</span>
          <span className={issues ? 'has-issues' : ''}>{tr('{v0} ta muammo', { v0: issues })}</span>
        </span>
      </button>
      {open && (
        <div className="chan-grid">
          {items.map((x) => <Card key={x.id} item={x} period={period} hours={hours} />)}
        </div>
      )}
    </section>
  )
}

export default function ChannelStatus({ data }) {
  const [period, setPeriod] = useState(7)
  if (!data) return null
  const items = data.groups.flatMap((g) => g.items.map((x) => ({ ...x, family: g.family })))
  if (items.length === 0) return null
  const groups = familyGroups(items)
  const periods = data.periods || [7, 15, 30]
  return (
    <section className="panel chan-panel">
      <div className="chan-panel__head">
        <div className="panel-head__t">
          <h2>{tr('Kanal holati')}</h2>
          <p>{tr("Har bir model alohida kuzatiladi: javob vaqti, uptime va oxirgi {v0} soat.", { v0: data.history_hours })}</p>
        </div>
        <div className="seg" role="group" aria-label={tr('Uptime davri')}>
          {periods.map((d) => (
            <button key={d} type="button" className={d === period ? 'is-on' : ''} aria-pressed={d === period} onClick={() => setPeriod(d)}>
              {tr('{v0} kun', { v0: d })}
            </button>
          ))}
        </div>
      </div>
      {groups.map(([family, list]) => (
        <Group key={family || 'media'} family={family} items={list} period={period} hours={data.history_hours} />
      ))}
      <div className="legend chan-legend">
        <span><i className="chan-strip__m is-ok" /> {tr('Ishladi')}</span>
        <span><i className="chan-strip__m is-warn" /> {tr('Zaxira orqali')}</span>
        <span><i className="chan-strip__m is-fail" /> {tr('Javob bermadi')}</span>
        <span><i className="chan-strip__m is-none" /> {tr("Ma'lumot yo'q")}</span>
      </div>
    </section>
  )
}
