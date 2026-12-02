// Pelican monitor (owner's call 2026-11-30): every hour the flagship models draw the hour's task
// (ten tasks take turns: a pelican on a bicycle, a growing tree, ...), and the last drawings sit
// side by side. A model that got worse, or was swapped for a
// weaker one, shows it at a glance. Data: /portal/status/pelican (backend app/pelican.py).
//
// A model whose channels are unwell skips its hour ("paused", so paying users keep the
// capacity). A card is never empty (owner's call 2026-12-03): a task that did not come out
// shows the model's last good drawing (`run.shown`), named by that drawing's own task and date,
// never passed off as the missing one. Which channel drew a picture is never shown here.
// Failures in a row share one card, so a bad day does not push the drawings out of sight.
//
// The drawings are pages written by a model: they are framed from the API, which serves them
// with a CSP sandbox, and the iframe is sandboxed too (scripts only, never same-origin).
import { useEffect, useRef, useState } from 'react'
import { translateText as tr } from '../i18n/index.jsx'
import { FAMILY_LABELS, FAMILY_ORDER, FamilyMark } from './Families.jsx'
import { IconX } from './icons.jsx'
import { fmtAgo, fmtDateTime, fmtNumber, fmtTime } from '../format.js'

const artUrl = (id) => `/portal/status/pelican/${id}.html`

const STATE_TEXT = { ok: 'Chizdi', fail: 'Chizmadi', drawing: 'Chizyapti', none: 'Navbatda', paused: 'Pauza', webchat: "O'yin hisobida" }
const ERROR_TEXT = {
  timeout: 'Vaqt tugadi',
  no_html: "Javob keldi, lekin rasm yo'q",
  interrupted: "To'xtatildi",
  no_answer: 'Javob bermadi',
}

function fmtTook(ms) {
  if (ms == null) return '—'
  const s = ms / 1000
  if (s < 60) return `${fmtNumber(s, 1)} ${tr('sek')}`
  return tr('{v0} daq {v1} sek', { v0: Math.floor(s / 60), v1: Math.round(s % 60) })
}

function failText(run) {
  if (run.error === 'http') return tr('Javob bermadi (HTTP {v0})', { v0: run.status })
  return tr(ERROR_TEXT[run.error] || ERROR_TEXT.no_answer)
}

function Frame({ id, label }) {
  return <iframe src={artUrl(id)} title={label} sandbox="allow-scripts" loading="lazy" tabIndex={-1} referrerPolicy="no-referrer" />
}

const lower = (t) => t.charAt(0).toLocaleLowerCase() + t.slice(1)

function Thumb({ run, label, count }) {
  if (!run.ok && run.shown) {
    return (
      <div className="pel-thumb pel-thumb--stand-in">
        <Frame id={run.shown.id} label={label} />
        <span className="pel-thumb__chip">{tr('Oxirgi yaxshi rasmi')}</span>
      </div>
    )
  }
  if (!run.ok) {
    return (
      <div className="pel-thumb pel-thumb--fail">
        <b>{tr('Rasm chiqmadi')}</b>
        <span>{failText(run)}</span>
        {count > 1 && <span>{tr('{v0} marta ketma-ket', { v0: count })}</span>}
      </div>
    )
  }
  return (
    <div className="pel-thumb">
      <Frame id={run.id} label={label} />
    </div>
  )
}

function ArtCard({ run, model, latest, saved, count, task, tasks, onOpen }) {
  const shown = run.ok ? run : run.shown            // what the card's picture really is
  const shownTask = run.ok ? task : (shown && tasks[shown.prompt]) || {}
  const label = tr('{v0}: {v1}', { v0: model.display_name, v1: tr(shownTask.title || task.title) })
  const badge = saved ? tr('Saqlangan') : latest ? tr('Eng so‘nggi') : null
  const body = (
    <>
      <Thumb run={run} label={label} count={count} />
      <div className="pel-card__meta">
        <div className="pel-card__row">
          <b>{tr(task.title)}</b>
          <i className={`pel-dot is-${run.ok ? 'ok' : 'fail'}`} aria-label={tr(run.ok ? 'Chizdi' : 'Chizmadi')} />
        </div>
        <div className="pel-card__row">
          <span className="pel-card__time">{fmtDateTime(run.ts)}</span>
          {badge && <span className="pel-latest">{badge}</span>}
        </div>
        {run.ok ? (
          <div className="pel-card__row pel-card__row--dim">
            <span>{model.display_name}</span>
            <span className="num">{fmtTook(run.duration_ms)}</span>
          </div>
        ) : (
          <>
            <div className="pel-card__row pel-card__row--fail"><span>{tr('Chizmadi: {v0}', { v0: lower(failText(run)) })}</span></div>
            {shown && (
              <div className="pel-card__row pel-card__row--dim">
                <span className="pel-card__shown">{tr('Rasmda: {v0}, {v1}', { v0: tr(shownTask.title || ''), v1: fmtDateTime(shown.ts) })}</span>
              </div>
            )}
          </>
        )}
      </div>
    </>
  )
  if (!shown) return <article className="pel-card is-fail">{body}</article>
  return (
    <button type="button" className={`pel-card${run.ok ? '' : ' is-stand-in'}`} onClick={() => onOpen(shown, model, shownTask)} aria-label={tr('{v0}, {v1}: kattalashtirish', { v0: label, v1: fmtDateTime(shown.ts) })}>
      {body}
    </button>
  )
}

// Newest first; failures in a row become one card; the last good drawing closes the strip
// when it is older than the kept results.
function stripItems(model) {
  const out = []
  for (const run of model.runs) {
    const prev = out[out.length - 1]
    if (!run.ok && prev && !prev.run.ok) prev.count += 1
    else out.push({ run, count: 1 })
  }
  if (model.saved) out.push({ run: model.saved, count: 1 })
  // While the model fails or pauses, its last good drawing is the one the page stands on.
  const good = out.find((x) => x.run.ok)
  if (good && out[0] !== good) good.saved = true
  return out
}

function Strip({ model, tasks, onOpen }) {
  const items = stripItems(model)
  if (!items.length) {
    return <p className="pel-empty">{model.state === 'drawing' ? tr('Birinchi rasm chizilmoqda…') : tr('Hali rasm yo‘q. Birinchisi bir soat ichida chiziladi.')}</p>
  }
  return (
    <div className="pel-strip">
      {items.map((x, i) => (
        <ArtCard key={x.run.id} run={x.run} model={model} latest={i === 0} saved={x.saved} count={x.count}
          task={tasks[x.run.prompt] || {}} tasks={tasks} onOpen={onOpen} />
      ))}
    </div>
  )
}

function nextText(group) {
  if (group.models.some((m) => m.state === 'drawing')) return tr('Hozir chizyapti')
  const next = group.models.map((m) => m.next_at).filter(Boolean)
  if (!next.length) return tr('Chizmaydi')      // only web-chat rows here
  const t = Math.min(...next)
  const now = Date.now() / 1000
  if (t <= now) return tr('Navbatda')
  // Within the cycle the next drawing is hours away; once all are drawn it is the next cycle's
  return t - now < 20 * 3600 ? fmtTime(t).slice(0, 5) : fmtDateTime(t)
}

function Group({ group, layout, tasks, onOpen }) {
  // Open on a model that draws: a web-chat row is a saved drawing, not the group's news.
  const first = group.models.find((m) => m.state !== 'webchat') || group.models[0]
  const [pick, setPick] = useState(first?.id)
  const current = group.models.find((m) => m.id === pick) || first
  const last = Math.max(0, ...group.models.map((m) => m.last_at || 0))
  const label = group.family ? tr(FAMILY_LABELS[group.family] || group.family) : tr('Boshqa')
  const shown = layout === 'compare' ? group.models : [current]
  return (
    <section className="pel-group">
      <aside className="pel-side">
        <div className="pel-side__head">
          <FamilyMark family={group.family} small />
          <h3>{label}</h3>
        </div>
        <ul className="pel-models" aria-label={tr('Modellar')}>
          {group.models.map((m) => (
            <li key={m.id}>
              <button type="button" className={layout !== 'compare' && m.id === current.id ? 'is-on' : ''}
                aria-pressed={layout !== 'compare' && m.id === current.id} disabled={layout === 'compare'}
                onClick={() => setPick(m.id)}>
                <i className={`pel-dot is-${m.state}`} aria-hidden="true" />
                <span>{m.display_name}</span>
                <small>{tr(STATE_TEXT[m.state] || STATE_TEXT.none)}</small>
              </button>
            </li>
          ))}
        </ul>
        <dl className="pel-facts">
          <div><dt>{tr('Oxirgi chizish')}</dt><dd>{last ? fmtAgo(last) : '—'}</dd></div>
          <div><dt>{tr('Keyingisi')}</dt><dd>{nextText(group)}</dd></div>
        </dl>
      </aside>
      <div className="pel-main">
        {shown.map((m) => (
          <div key={m.id} className="pel-lane">
            <div className="pel-lane__head">
              <b>{layout === 'compare' ? m.display_name : tr("So'nggi rasmlar")}</b>
              {layout !== 'compare' && <span>{tr('{v0}: {v1}', { v0: m.display_name, v1: tr(STATE_TEXT[m.state] || STATE_TEXT.none) })}</span>}
              <span>{tr('Avval yangilari, {v0} tagacha', { v0: m.runs.length || 10 })}</span>
            </div>
            {m.state === 'webchat' && (
              <p className="pel-note pel-note--plain">
                {tr('Bu model o‘z hisobida chizmaydi: shunday rasm chizish hisobni bloklab qo‘yadi. Oxirgi yaxshi rasm sanasi bilan saqlanadi.', {})}
              </p>
            )}
            {m.state === 'paused' && (
              <p className="pel-note">
                {tr('Soat {v0} dagi chizish o‘tkazib yuborildi: model hozir beqaror, uning quvvati foydalanuvchilar so‘rovlariga qoldirildi.', { v0: fmtTime(m.paused_at).slice(0, 5) })}
              </p>
            )}
            <Strip model={m} tasks={tasks} onOpen={onOpen} />
          </div>
        ))}
      </div>
    </section>
  )
}

function Viewer({ open, onClose }) {
  const ref = useRef(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal()
    if (!open && d.open) d.close()
  }, [open])
  return (
    <dialog ref={ref} className="pel-viewer" onClose={onClose} onClick={(e) => { if (e.target === ref.current) onClose() }}>
      {open && (
        <div className="pel-viewer__box">
          <header>
            <div>
              <b>{open.model.display_name}: {tr(open.task.title)}</b>
              <span>{fmtDateTime(open.run.ts)}, {fmtTook(open.run.duration_ms)}</span>
              <q lang="en">{open.task.text}</q>
            </div>
            <button type="button" className="icon-btn" onClick={onClose} aria-label={tr('Yopish')}><IconX /></button>
          </header>
          <iframe src={artUrl(open.run.id)} title={tr('{v0}: {v1}', { v0: open.model.display_name, v1: tr(open.task.title) })} sandbox="allow-scripts" referrerPolicy="no-referrer" />
        </div>
      )}
    </dialog>
  )
}

export default function PelicanMonitor({ data }) {
  const [layout, setLayout] = useState('single')
  const [open, setOpen] = useState(null)
  if (!data) return null
  const groups = [...data.groups].sort((a, b) => {
    const ia = FAMILY_ORDER.indexOf(a.family), ib = FAMILY_ORDER.indexOf(b.family)
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  })
  const count = groups.reduce((n, g) => n + g.models.length, 0)
  const tasks = Object.fromEntries(data.prompts.map((p) => [p.key, p]))
  const now = tasks[data.current] || data.prompts[0], next = tasks[data.next]
  return (
    <section className="panel pel-panel">
      <div className="chan-panel__head">
        <div className="panel-head__t">
          <h2>{tr('Pelican monitor')}</h2>
          <p>{tr('Flagman modellar 10 ta vazifaning har birini bir martadan chizadi. Chizilgan rasmlar saqlanadi va har 3 kunda hammasi yangidan chiziladi. Model sifati pasaysa yoki almashtirilsa, rasmlarda ko‘rinadi.')}</p>
        </div>
        <div className="seg" role="group" aria-label={tr("Ko'rinish")}>
          <button type="button" className={layout === 'single' ? 'is-on' : ''} aria-pressed={layout === 'single'} onClick={() => setLayout('single')}>{tr('Bitta model')}</button>
          <button type="button" className={layout === 'compare' ? 'is-on' : ''} aria-pressed={layout === 'compare'} onClick={() => setLayout('compare')}>{tr('Taqqoslash')}</button>
        </div>
      </div>
      <div className="pel-prompt">
        <span>{tr('Shu soatdagi vazifa')}</span>
        <b>{tr(now.title)}</b>
        <q lang="en">{now.text}</q>
        {next && <small>{tr('Soat {v0} dan: {v1}', { v0: fmtTime(data.next_at).slice(0, 5), v1: tr(next.title) })}</small>}
      </div>
      <ul className="pel-tasks" aria-label={tr('Vazifalar navbati')}>
        {data.prompts.map((p) => <li key={p.key} className={p.key === now.key ? 'is-on' : ''} title={p.text}>{tr(p.title)}</li>)}
      </ul>
      <p className="pel-count">
        {tr('{v0} ta brend, {v1} ta model', { v0: groups.length, v1: count })}
        <span>{data.cycle_ends ? tr('Hammasi {v0} da yangilanadi', { v0: fmtDateTime(data.cycle_ends) }) : tr('Har soatda yangi rasm')}</span>
      </p>
      {count === 0 && <p className="pel-empty">{tr('Hozircha kuzatiladigan model yo‘q.')}</p>}
      {groups.map((g) => <Group key={g.family || 'other'} group={g} layout={layout} tasks={tasks} onOpen={(run, model, task) => setOpen({ run, model, task })} />)}
      <Viewer open={open} onClose={() => setOpen(null)} />
    </section>
  )
}
