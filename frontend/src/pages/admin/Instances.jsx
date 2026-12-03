import { translateText as tr, useLang as useLocaleRefresh } from '../../i18n/index.jsx'
import { useMemo, useState } from 'react'
import { api } from '../../api.js'
import { Empty, ErrorNote, Loading, Modal, useLoad, useToast } from '../../components/ui.jsx'
import { fmtAgo, fmtClock, fmtDateTime, fmtDuration } from '../../format.js'

// A limit ends today (clock is enough); a dated suspension can be a week away (date too).
const fmtReset = (ts) => (ts - Date.now() / 1000 > 20 * 3600 ? fmtDateTime(ts) : fmtClock(ts))

// Cluster browser instances: status and control without opening VNC.
// No action restarts instansiya — login cookies are preserved.

const STATE = {
  ok: { label: 'Ishlayapti', tone: 'is-ok', dot: 'dot--on' },
  resting: { label: 'Dam olyapti', tone: 'is-cool', dot: 'dot--off' },
  login: { label: 'Login kerak', tone: 'is-cool', dot: 'dot--off' },
  captcha: { label: 'Bot tekshiruvi — ekran orqali yeching', tone: 'is-cool', dot: 'dot--off' },
  dialog: { label: 'Ochiq oyna javob kutyapti', tone: 'is-cool', dot: 'dot--off' },
  crashed: { label: 'Sahifa qulagan', tone: 'is-cool', dot: 'dot--off' },
  no_tab: { label: 'Provayder tabi topilmadi', tone: 'is-cool', dot: 'dot--off' },
  down: { label: 'BK javob bermayapti', tone: 'is-cool', dot: 'dot--off' },
}

const ACTIONS = {
  probe: 'Sessiyani tekshirish',
  reload: 'Sahifani qayta yuklash',
  cleanup: 'Chatlarni tozalash',
  cleanup_dry: 'Tozalash (quruq sinov)',
  probe_tab: 'Tabni tekshirish',
  reload_tab: 'Tabni qayta yuklash',
  reopen_flow: 'Flow tabini ochish',
  vnc_open: 'Ekran ochildi',
  vnc_session: 'Ekran sessiyasi',
  recover_memory: 'Tabni tiklash (xotira)',
  memory_recovered: 'Avto: tab tiklandi (xotira)',
  memory_recover_unverified: 'Avto: tab tiklandi, sessiya tasdiqlanmadi',
  memory_session_lost: 'Avto: tiklashdan keyin sessiya yo\'qoldi',
  memory_reopen_failed: 'Avto: sayt tabi qayta ochilmadi',
  memory_recover_failed: 'Avto: tiklash xatosi',
  memory_skipped: 'Avto: tiklash o\'tkazib yuborildi',
}

const BLOCK_REASON = {
  login_required: 'login kerak',
  captcha: 'bot tekshiruvi',
  reopen_failed: 'sayt tabi qayta ochilmagan',
}

// Brand names of the sites behind the tabs (shown as they are in every language)
const MODEL = { chatgpt: 'ChatGPT', deepseek: 'DeepSeek', qwen: 'Qwen', gemini: 'Gemini', flow: 'Flow',
  grok: 'Grok', venice: 'Venice', kimi: 'Kimi' }
const modelName = (m) => MODEL[m] || m || '—'

// What only the owner can fix (cluster `instances.attention_code`)
const ATTENTION = {
  login: 'Login kerak',
  captcha: 'Bot tekshiruvi — ekran orqali yeching',
  no_chat_input: "Kiritish maydoni yo'q — login chiqib ketgan bo'lishi mumkin",
  page_broken: 'Sahifa ochilmayapti',
  flow_not_onboarded: "Flow birinchi kirish ekranlari o'tilmagan",
  flow_restricted: 'Flow akkauntni cheklagan (yosh cheklovi)',
  flow_missing: "Flow tabi yo'q",
  dialog: 'Ochiq oyna javob kutyapti',
  down: 'BK javob bermayapti',
  no_tab: 'Provayder tabi topilmadi',
}

// Why a tab rests (cluster `_cooldown_reason`)
const COOL = {
  quota: 'limit',
  rate_limit: 'tezlik cheklovi',
  login: 'login kerak',
  captcha: 'bot tekshiruvi',
  timeout: 'javob kechikdi',
  transport: 'aloqa uzildi',
  provider: 'provayder xatosi',
  hourly_cap: 'soatlik chegara',
  streak: 'ketma-ket xatolar',
  no_chat_input: "kiritish maydoni yo'q",
  login_required: 'login kerak',
  manual: "qo'lda",
}

// One line under a tab: why it rests (an owner task is its state line instead)
function tabNote(t) {
  if (t.attention) return null
  if (t.notice?.kind === 'limit' || (t.cooldown_reason === 'quota' && t.cooldown_until)) {
    return t.cooldown_until ? tr("Limit · {v0} da tiklanadi", { v0: fmtReset(t.cooldown_until) }) : tr('Limit')
  }
  if (t.cooldown_left > 0) {
    return tr("Dam: {v0} · {v1}", { v0: fmtDuration(t.cooldown_left), v1: tr(COOL[t.cooldown_reason] || t.cooldown_reason || '') })
  }
  if (t.last_probe && !t.last_probe.ok) return tr("Tekshiruv: {v0}", { v0: t.last_probe.reason })
  return null
}

function DialogQuote({ dialog }) {
  useLocaleRefresh()
  if (!dialog?.text) return null
  return (
    <div className="inst-dialog">
      <q>{dialog.text}</q>
      {dialog.buttons?.length > 0 && <small>{tr("Tugmalar: {v0} — faqat o'zingiz bosasiz", { v0: dialog.buttons.join(' · ') })}</small>}
    </div>
  )
}

// One row per tab: a Gemini browser also carries Flow, and each has its own state
function TabRow({ t, many, busy, onReload }) {
  useLocaleRefresh()
  const st = STATE[t.state] || { label: t.state, dot: 'dot--off' }
  const note = tabNote(t)
  const dialog = t.notice?.kind === 'dialog' ? t.notice : null
  const tone = t.state === 'ok' ? '' : t.state === 'resting' && !t.attention ? 'is-rest' : 'is-off'
  // The resting line already names a limit or a rate limit: the raw code would repeat it
  const showErr = t.last_error && !(t.cooldown_left > 0 && ['quota', 'rate_limit'].includes(t.last_error))
  return (
    <li className={`inst-tab ${tone}`}>
      <div className="inst-tab__top">
        <span className={`dot ${st.dot}`} />
        <b>{modelName(t.model)}</b>
        <span className="inst-tab__state">{tr(t.busy ? "So'rov bajaryapti" : (ATTENTION[t.attention] || st.label))}</span>
        {many && (
          <button type="button" className="inst-tab__btn" disabled={busy} onClick={onReload}
                  title={tr("Faqat shu tabni qayta yuklash — login saqlanadi")} aria-label={tr("Faqat shu tabni qayta yuklash — login saqlanadi")}>
            ↻
          </button>
        )}
      </div>
      {note && <div className="inst-tab__note">{note}</div>}
      {dialog && <DialogQuote dialog={dialog} />}
      {showErr && <div className="inst-tab__err inst-clip" title={tr(t.last_error)}>{tr("Oxirgi xato: {v0}", { v0: t.last_error })}</div>}
    </li>
  )
}

// Renderer memory: RAM + swap of the site's process (the cluster reads it from /proc)
function MemoryBar({ mem, threshold }) {
  useLocaleRefresh()
  if (!mem || mem.renderer_rss_mb == null) return null
  const total = mem.renderer_rss_mb + mem.renderer_swap_mb
  const pct = threshold ? Math.min(100, Math.round((total / threshold) * 100)) : 0
  const tone = mem.over_threshold || pct >= 100 ? 'is-bad' : pct >= 75 ? 'is-warn' : ''
  return (
    <div className={`inst-mem ${tone}`}>
      <div className="inst-mem__top">
        <span>{tr("Xotira")}</span>
        <b>{tr(total)} MB{tr(threshold ? <small> / {tr(threshold)}</small> : null)}</b>
      </div>
      {tr(threshold ? <div className="inst-mem__bar"><i style={{ width: `${pct}%` }} /></div> : null)}
      <div className="inst-mem__sub">
        RAM {tr(mem.renderer_rss_mb)} {tr("· swap")} {tr(mem.renderer_swap_mb)}
        {mem.recoveries_24h > 0 && <> {tr("· 24 soatda")} {tr(mem.recoveries_24h)} {tr("tiklash")}</>}
      </div>
    </div>
  )
}

// Per-provider cleanup policy (cluster `CLEANUP_POLICY`). The rules live in the cluster —
// this is only the explanation.
const POLICY = {
  registry: {
    card: (c) => tr("Shlyuz chatlari · reyestrda {v0} ta", { v0: (c.registry_size ?? '?') }),
    rule: <>{tr("Faqat")} <b>{tr("shlyuz o'zi yaratgan")}</b> {tr("(reyestrdagi), 7 kundan yangi va pin qilinmagan chatlar o'chiriladi. Reyestrda yo'q chatlarga — jumladan shaxsiy chatlaringizga — tegilmaydi.")}</>,
  },
  pin: {
    card: () => tr("Pin qilinmaganlar"),
    rule: <><b>{tr("Pin qilinmagan")}</b> {tr("chatlar o'chiriladi (eng yangilari qoladi). Saqlab qolmoqchi bo'lgan chatni avval provayderda pin qiling — pin qilinganlarga tegilmaydi.")}</>,
  },
  all: {
    card: () => tr("Barcha chatlar"),
    rule: <>{tr("Bu akkauntdagi")} <b>{tr("barcha")}</b> {tr("chatlar o'chiriladi — egasi bu akkauntdagi chatlarning hammasi keraksiz ekanini tasdiqlagan.")}</>,
  },
}

function TitleList({ title, items, extra }) {
  useLocaleRefresh()
  if (!items?.length) return null
  return (
    <details style={{ marginTop: 8 }}>
      <summary className="small">{tr(title)} ({tr(items.length)}{tr(extra ? '+' : '')})</summary>
      <ol className="small" style={{ maxHeight: 220, overflow: 'auto', margin: '6px 0 0', paddingLeft: 22 }}>
        {items.map((t, i) => <li key={i}>{t || <span className="dim">{tr("(sarlavhasiz)")}</span>}</li>)}
      </ol>
    </details>
  )
}

function InstanceCard({ it, vncEnabled, threshold, onDone }) {
  useLocaleRefresh()
  const toast = useToast()
  const [pending, setPending] = useState('')
  const [plan, setPlan] = useState(null)
  const [confirmRecover, setConfirmRecover] = useState(false)
  const mem = it.memory
  const restartsinstansiya = mem?.method === 'restart'
  const st = STATE[it.state] || { label: it.state, tone: '', dot: 'dot--off' }
  const tab = it.tabs?.[0]
  const many = (it.tabs?.length || 0) > 1
  const cleanup = it.tabs?.find((t) => t.cleanup?.supported)?.cleanup
  const busy = !!pending || it.busy

  const run = async (action, body, key = action) => {
    setPending(key)
    try {
      const r = await api.post(`/portal/admin/instances/${it.instance}/${action}`, body)
      toast(tr(r.summary || 'Bajarildi'), r.ok === false ? 'error' : 'ok')
      return r
    } catch (e) {
      toast(e, 'error')
      return null
    } finally {
      setPending('')
      onDone()
    }
  }

  const dryRun = async () => {
    const r = await run('cleanup', { dry_run: true })
    if (r) setPlan(r.tabs?.[0] || {})
  }

  const openVnc = () => window.open(`/app/admin/vnc/${it.instance}`, `sf-vnc-${it.instance}`, 'noopener')

  return (
    <div className={`inst-card ${st.tone}`}>
      <div className="inst-card__head">
        <b>#{it.instance} {it.models?.length ? it.models.map(modelName).join(', ') : '—'}</b>
        <small>:{tr(it.port)}</small>
      </div>
      <div className="inst-card__state">
        <span className={`dot ${st.dot}`} />
        {tr(st.label)}
        {it.busy && <span className="muted"> {tr("· amal bajarilyapti…")}</span>}
      </div>

      {it.tabs?.length > 0 && (
        <ul className="inst-tabs">
          {it.tabs.map((t) => (
            <TabRow key={t.tab_id} t={t} many={many} busy={busy}
                    onReload={() => run('reload', { model: t.model }, `reload:${t.model}`)} />
          ))}
          {it.flow_missing && (
            <li className="inst-tab is-off">
              <div className="inst-tab__top"><span className="dot dot--off" /><b>Flow</b><span className="inst-tab__state">{tr(ATTENTION.flow_missing)}</span></div>
            </li>
          )}
        </ul>
      )}

      <MemoryBar mem={mem} threshold={threshold} />

      <dl className="inst-card__facts">
        {tab?.last_probe && <>
          <dt>{tr("Tekshirildi")}</dt>
          <dd>{fmtAgo(Math.max(...it.tabs.map((t) => t.last_probe?.ts || 0)))}</dd>
        </>}
        {cleanup && <>
          <dt>{tr("Tozalash")}</dt>
          <dd title={POLICY[cleanup.policy] ? undefined : cleanup.policy}>{tr(POLICY[cleanup.policy]?.card(cleanup) || cleanup.policy)}</dd>
        </>}
        {mem?.last_result && <>
          <dt>{tr("Tiklash")}</dt>
          <dd className="inst-clip" title={tr(mem.last_result.summary)}>{tr(mem.last_result.ok ? 'muvaffaqiyatli' : 'muammo')} · {fmtAgo(mem.last_result.ts)}</dd>
        </>}
        {it.last_action && <>
          <dt>{tr("Oxirgi amal")}</dt>
          <dd className="inst-clip" title={it.last_action.summary || ''}>{tr(ACTIONS[it.last_action.action] || it.last_action.action)} · {fmtAgo(it.last_action.ts)}</dd>
        </>}
      </dl>

      {(mem?.blocked || (it.state === 'down' && it.last_error)) && (
        <div className="inst-card__alert">
          {mem?.blocked && (
            <div title={tr("ekran orqali tekshiring; sessiya joyida bo'lsa, \"RAM bo'shatish\" blokni olib tashlaydi.")}> {tr("Avto-tiklash to'xtatilgan:")} {tr(BLOCK_REASON[mem.blocked.reason] || mem.blocked.reason)} ({fmtAgo(mem.blocked.ts)})
            </div>
          )}
          {it.state === 'down' && it.last_error && <div className="inst-clip" title={tr(it.last_error)}>{tr("Oxirgi xato: {v0}", { v0: it.last_error })}</div>}
        </div>
      )}

      <div className="inst-card__actions">
        <button type="button" className="btn btn--small" disabled={busy} onClick={() => run('probe')}>
          {tr(pending === 'probe' ? tr("Tekshirilmoqda…") : 'Tekshirish')}
        </button>
        <button type="button" className="btn btn--small" disabled={busy} onClick={() => run('reload')}
                title={many ? tr("Barcha tablarni qayta yuklash — login saqlanadi") : undefined}>
          {tr(pending.startsWith('reload') ? tr("Yuklanmoqda…") : tr(many ? "Hammasini yuklash" : "Qayta yuklash"))}
        </button>
        {it.flow_missing && (
          <button type="button" className="btn btn--small" disabled={busy} onClick={() => run('reopen-flow')}
                  title={tr("Shu brauzerda yangi Flow tabi ochiladi — brauzer qayta ishga tushmaydi")}>
            {pending === 'reopen-flow' ? tr("Ochilmoqda…") : tr("Flow tabini ochish")}
          </button>
        )}
        {cleanup && (
          <button type="button" className="btn btn--small" disabled={busy} onClick={dryRun}>
            {tr(pending === 'cleanup' ? tr("Hisoblanmoqda…") : tr("Chat tozalash"))}
          </button>
        )}
        {tab && (
          <button type="button" className="btn btn--small" disabled={busy} onClick={() => setConfirmRecover(true)}
                  title={restartsinstansiya ? tr("Instansiyani qayta ishga tushirish — login saqlanadi")
                                        : tr("Tabni yangi renderer'da qayta ochish — instansiya qayta ishga tushmaydi")}>
            {tr(pending === 'recover-memory' ? tr("Boshlanmoqda…") : tr("RAM bo'shatish"))}
          </button>
        )}
        <button type="button" className="btn btn--small btn--primary inst-card__vnc" disabled={!vncEnabled} onClick={openVnc}> {tr("Ekranni ochish")} </button>
      </div>
      {confirmRecover && (
        <Modal title={`#${it.instance}: tabni tiklash`} onClose={() => setConfirmRecover(false)}
          actions={<>
            <button type="button" className="btn" onClick={() => setConfirmRecover(false)}>{tr("Bekor qilish")}</button>
            <button type="button" className="btn btn--primary"
                    onClick={() => { setConfirmRecover(false); run('recover-memory') }}> {tr("Tiklash")} </button>
          </>}>
          {restartsinstansiya
            ? <p>{tr("Bu instansiyada tabni qayta ochish xotirani bo'shatmaydi, shuning uchun")} <b>{tr("instansiya qayta ishga tushiriladi")}</b> {tr("(faqat shu instansiya). Login diskda saqlanadi va restartdan omon qoladi; oldin cookie zaxirasi olinadi.")}</p>
            : <p>{tr("Provayder tabi yopilib, sayt yangi tabda (yangi renderer jarayonida) qayta ochiladi — renderer to'plagan xotira bo'shaydi. instansiya qayta ishga tushirilmaydi, login cookie'lariga tegilmaydi.")}</p>}
          <ul className="small" style={{ marginTop: 8 }}>
            <li>{tr("Tiklashdan oldin va keyin sessiya tekshiriladi; sessiya yo'qolsa — Telegram'ga xabar ketadi va avto-tiklash shu instansiyada to'xtatiladi.")}</li>
            <li>{tr("Jonli so'rov tugashi kutiladi (30 soniyagacha); tiklash odatda 15–40 soniya oladi va bu vaqtda instansiya so'rov qabul qilmaydi.")}</li>
            {mem?.renderer_rss_mb != null && <li>{tr("Hozir:")} {tr(mem.renderer_rss_mb)} {tr("MB RAM +")} {tr(mem.renderer_swap_mb)} {tr("MB swap.")}</li>}
          </ul>
        </Modal>
      )}
      {plan && (
        <Modal title={tr("#{v0}: eski chatlarni tozalash", { v0: (it.instance) })} onClose={() => setPlan(null)}
          actions={<>
            <button type="button" className="btn" onClick={() => setPlan(null)}>{tr("Bekor qilish")}</button>
            <button type="button" className="btn btn--danger" disabled={!plan.would_delete}
                    onClick={() => { setPlan(null); run('cleanup', { dry_run: false }) }}>
              {tr(plan.would_delete ? tr("{v0} ta chatni o'chirish", { v0: (plan.would_delete) }) : tr("O'chiriladigan chat yo'q"))}
            </button>
          </>}>
          <p>{tr(POLICY[plan.policy]?.rule)}</p>
          <ul className="small" style={{ marginTop: 8 }}>
            <li>{tr("O'chiriladi:")} <b>{tr(plan.would_delete ?? 0)}</b>{tr(plan.later > 0 ? tr("(yana {v0} tasi keyingi yurishlarda)", { v0: (plan.later) }) : '')}</li>
            <li>{tr("Himoyalangan / qoladi:")} {tr(plan.protected ?? 0)}</li>
            {plan.skipped > 0 && <li>{tr("O'tkazib yuborildi (holatini o'qib bo'lmadi):")} {tr(plan.skipped)}</li>}
            <li>{tr("Yon panelda:")} {tr(plan.rows ?? 0)}{tr(plan.registry_size != null ? `, reyestrda: ${plan.registry_size}` : '')}{tr(plan.complete === false ? tr("(ro'yxat to'liq yuklanmadi)") : '')}</li>
          </ul>
          <TitleList title={tr("O'chiriladigan chatlar")} items={plan.delete_titles} extra={plan.would_delete > (plan.delete_titles?.length || 0)} />
          <TitleList title={tr("Qoladigan chatlar")} items={plan.protect_titles} extra={plan.protected > (plan.protect_titles?.length || 0)} />
          <p className="muted small" style={{ marginTop: 8 }}>{tr("O'chirish fonda bajariladi (~5–7 soniya/chat); bu vaqtda shu instansiya so'rov qabul qilmaydi. Natija pastdagi jurnalda ko'rinadi.")}</p>
        </Modal>
      )}
    </div>
  )
}

const needsOwner = (it) => (it.attention?.length || 0) > 0 || !!it.flow_missing
const limitTabs = (it) => (it.tabs || []).filter((t) => t.cooldown_reason === 'quota' || t.notice?.kind === 'limit')

// Everything that waits for the owner, at the top of the page
function AttentionPanel({ items, vncEnabled }) {
  useLocaleRefresh()
  const rows = []
  for (const it of items) {
    for (const a of it.attention || []) rows.push({ it, a })
    if (it.flow_missing) rows.push({ it, a: { model: 'flow', code: 'flow_missing' } })
  }
  const limits = items.flatMap((it) => limitTabs(it).map((t) => ({ it, t })))
  const openVnc = (n) => window.open(`/app/admin/vnc/${n}`, `sf-vnc-${n}`, 'noopener')
  return (
    <div className={`inst-attn panel ${rows.length ? 'is-on' : ''}`}>
      <div className="inst-attn__head">
        <h2>{tr(rows.length ? "Sizni kutyapti" : "Sizning aralashuvingiz kerak emas")}</h2>
        {rows.length > 0 && <span className="tag tag--bad">{rows.length}</span>}
      </div>
      {rows.length > 0 && (
        <ul className="inst-attn__list">
          {rows.map(({ it, a }, i) => (
            <li key={`${it.instance}-${a.model}-${a.code}-${i}`}>
              <div className="inst-attn__what">
                <b>#{it.instance}{a.model ? ` ${modelName(a.model)}` : ''}</b>
                <span>{tr(ATTENTION[a.code] || a.code)}</span>
                {a.dialog && <DialogQuote dialog={a.dialog} />}
              </div>
              <button type="button" className="btn btn--small" disabled={!vncEnabled} onClick={() => openVnc(it.instance)}>{tr("Ekranni ochish")}</button>
            </li>
          ))}
        </ul>
      )}
      {limits.length > 0 && (
        <p className="inst-attn__limits">
          <span>{tr("Limitda:")}</span>{' '}
          {limits.map(({ it, t }, i) => (
            <span key={`${it.instance}-${t.tab_id}`} className="nowrap">
              #{it.instance} {modelName(t.model)}{t.cooldown_until ? ` · ${fmtReset(t.cooldown_until)}` : ''}{i < limits.length - 1 ? ', ' : ''}
            </span>
          ))}
          <span className="dim"> {tr("— vaqti kelganda o'zi tiklanadi.")}</span>
        </p>
      )}
    </div>
  )
}

export default function Instances() {
  useLocaleRefresh()
  const { data, error, reload } = useLoad(() => api.get('/portal/admin/instances'), [], { refreshMs: 10_000 })
  const items = data?.instances || []
  const sys = data?.system
  const guard = data?.memory_guard
  const [filter, setFilter] = useState('all')
  const models = useMemo(() => [...new Set(items.flatMap((it) => it.models || []))].sort(), [items])
  const shown = items.filter((it) => filter === 'all' ? true
    : filter === 'attention' ? needsOwner(it)
    : filter === 'limit' ? limitTabs(it).length > 0
    : (it.models || []).includes(filter))
  const chips = [
    ['all', tr('Hammasi'), items.length],
    ['attention', tr("E'tibor kerak"), items.filter(needsOwner).length],
    ['limit', tr('Limitda'), items.filter((it) => limitTabs(it).length > 0).length],
    ...models.map((m) => [m, modelName(m), items.filter((it) => (it.models || []).includes(m)).length]),
  ]

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{tr("Instansiyalar")}</h1>
          <p>{tr("Har instansiya holati va ekranga kirmasdan boshqarish. Amallar instansiyani qayta ishga tushirmaydi — loginlar saqlanadi. Sahifa 10 soniyada yangilanadi.")}</p>
        </div>
        <button type="button" className="btn btn--small" onClick={reload}>{tr("Yangilash")}</button>
      </div>
      <ErrorNote error={error} retry={reload} />
      {!data && !error && <Loading rows={3} />}
      {data && !data.vnc_enabled && (
        <div className="alert alert--warn" style={{ marginBottom: 16 }}>{tr("Ekran sozlanmagan: serverda ekran paroli berilmagan.")}</div>
      )}
      {sys?.swap_total_mb > 0 && (
        <div className={`alert ${sys.swap_percent >= 80 ? 'alert--warn' : ''}`} style={{ marginBottom: 16 }}>
          {/* "swap" is kept next to the number: wrapped onto its own line it read as
              though 5% of the SERVER were busy, which is a different thing entirely. */} {tr("Server:")} <b style={{ whiteSpace: 'nowrap' }}>{tr("swap")} {tr(sys.swap_percent)}{tr("% band")}</b>{' '}
          ({tr(sys.swap_used_mb)} / {tr(sys.swap_total_mb)} {tr("MB),")} <span style={{ whiteSpace: 'nowrap' }}>{tr("bo'sh RAM")} {tr(sys.mem_available_mb)} / {tr(sys.mem_total_mb)} MB</span>.
          {guard && (guard.enabled
            ? <span className="dim"> {tr("Avto-tiklash: sahifa xotirasi {v0} MB dan oshsa, kamida {v1} daqiqa oraliq bilan, kuniga {v2} martagacha.", { v0: guard.threshold_mb, v1: Math.round(guard.min_gap / 60), v2: guard.max_per_day })}</span>
            : <span className="dim"> {tr("Avto-tiklash o'chiq.")}</span>)}
        </div>
      )}
      {data && items.length === 0 && <Empty title={tr("Instansiya yo'q")}>{tr("BK'da CDP porti sozlanmagan.")}</Empty>}
      {items.length > 0 && <AttentionPanel items={items} vncEnabled={!!data.vnc_enabled} />}
      {items.length > 0 && (
        <div className="chips inst-chips" role="group" aria-label={tr("Filtr")}>
          {chips.map(([key, label, n]) => (
            <button key={key} type="button" className={`chip ${filter === key ? 'is-on' : ''}`} aria-pressed={filter === key}
                    onClick={() => setFilter(key)}>{label}<b>{n}</b></button>
          ))}
        </div>
      )}
      {items.length > 0 && shown.length === 0 && <Empty title={tr("Bu filtrga mos instansiya yo'q")} />}
      {shown.length > 0 && (
        <div className="inst-grid">
          {shown.map((it) => <InstanceCard key={it.port} it={it} vncEnabled={!!data.vnc_enabled} threshold={guard?.threshold_mb} onDone={reload} />)}
        </div>
      )}
      {data?.audit && (
        <div className="block panel">
          <div className="panel-head"><h2>{tr("Amallar jurnali")}</h2></div>
          {data.audit.length === 0 ? <Empty title={tr("Hali amal bajarilmagan")} /> : (
            <div className="table-wrap"><table className="table">
              <thead><tr><th>{tr("Vaqt")}</th><th>{tr("Kim")}</th><th>{tr("Instansiya")}</th><th>{tr("Amal")}</th><th>{tr("Natija")}</th></tr></thead>
              <tbody>
                {data.audit.map((a) => (
                  <tr key={a.id}>
                    <td className="muted nowrap">{fmtDateTime(a.created_at)}</td>
                    <td>{tr(a.admin_email)}</td>
                    <td>#{a.target.replace('instance:', '')}</td>
                    <td>{tr(ACTIONS[a.action] || a.action)}</td>
                    <td><span className={`tag ${a.ok ? 'tag--ok' : 'tag--bad'}`}>{tr(a.ok ? 'OK' : tr("Xato"))}</span> <span className="dim small">{tr(a.detail)}</span></td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
        </div>
      )}
    </>
  )
}
