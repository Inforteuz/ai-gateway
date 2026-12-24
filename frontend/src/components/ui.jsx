import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTheme } from '../theme.js'
import { api } from '../api.js'
import { useAuth } from '../auth.js'
import { LANGS, getLang, getUsdRate, sourceKey, translate, useLang, useT } from '../i18n/index.jsx'
import { fadeOutCopy } from '../motion.js'
import { rolling } from './Rolling.jsx'
import { IconAlert, IconCheck, IconCopy, IconEye, IconEyeOff, IconMoon, IconSun, IconSunMoon, IconX } from './icons.jsx'

// ---------- theme toggle ----------
export function ThemeToggle() {
  useLocaleRefresh()
  const { mode, cycle } = useTheme()
  const t = useT()
  const title = t('theme.title', { mode: t(`theme.${mode}`) })
  return (
    <button type="button" className="theme-toggle" onClick={cycle} title={tr(title)} aria-label={tr(title)}>
      {mode === 'auto' && <IconSunMoon width="18" height="18" />}
      {mode === 'light' && <IconSun width="18" height="18" />}
      {mode === 'dark' && <IconMoon width="18" height="18" />}
    </button>
  )
}

// ---------- language switcher ----------
export function LangSwitch() {
  useLocaleRefresh()
  const { lang, setLang } = useLang()
  const t = useT()
  return (
    <div className="lang-switch" role="group" aria-label={t('lang.label')}>
      {LANGS.map((l) => (
        <button key={l} type="button" className={l === lang ? 'is-on' : ''} aria-pressed={l === lang}
                title={t(`lang.name.${l}`)} onClick={() => setLang(l)}>
          {l.toUpperCase()}
        </button>
      ))}
    </div>
  )
}

// ---------- display currency (so'm / $) ----------
// Only a view: balances and payments stay in so'm. Hidden until the server has a rate.
// Signed in, the choice is the account's (users.currency): it follows the user to every device.
export function useChooseCurrency() {
  const { setCurrency } = useLang()
  const auth = useAuth()
  return useCallback((c) => {
    setCurrency(c)
    if (auth?.user) api.put('/portal/account/currency', { currency: c }).catch(() => { /* kept locally */ })
  }, [setCurrency, auth?.user])  // always sent: auth.user may still hold the previous choice
}

export function CurrencySwitch({ className = '' }) {
  const { currency } = useLang()
  const choose = useChooseCurrency()
  if (!(getUsdRate() > 0)) return null
  const label = tr('Valyuta')
  return (
    <div className={`lang-switch cur-switch ${className}`} role="group" aria-label={label} title={label}>
      {[['uzs', tr("so'm")], ['usd', '$']].map(([c, text]) => (
        <button key={c} type="button" className={currency === c ? 'is-on' : ''} aria-pressed={currency === c}
                onClick={() => choose(c)}>{text}</button>
      ))}
    </div>
  )
}

// ---------- password field (with an eye toggle) ----------
export function PasswordInput({ value, onChange, ...props }) {
  useLocaleRefresh()
  const [show, setShow] = useState(false)
  const t = useT()
  return (
    <span className="pw-wrap">
      <input {...props} type={show ? 'text' : 'password'} className="input pw-input"
             value={value} onChange={onChange} />
      <button type="button" className="pw-eye" onClick={() => setShow((s) => !s)}
              tabIndex={-1} aria-label={show ? t('pw.hideLabel') : t('pw.showLabel')}
              title={show ? t('pw.hide') : t('pw.show')}>
        {show ? <IconEyeOff width="18" height="18" /> : <IconEye width="18" height="18" />}
      </button>
    </span>
  )
}

// ---------- logo ----------
export function Logo({ size = 36, title }) {
  useLocaleRefresh()
  // Neutral mark: a spark inside a rounded square. Its color comes from the design
  // system's primary color (--primary), so it adapts to light and dark mode.
  // public/logo.svg and favicon.svg are static copies of this mark.
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className="brand-logo"
      role={title ? 'img' : undefined}
      aria-label={title || undefined}
      aria-hidden={title ? undefined : true}
      style={{ display: 'block', flex: '0 0 auto' }}
    >
      <rect width="32" height="32" rx="8" fill="var(--primary, #00875a)" />
      <path d="M16 7c1 5 4 8 9 9-5 1-8 4-9 9-1-5-4-8-9-9 5-1 8-4 9-9z" fill="#ffffff" />
    </svg>
  )
}

// ---------- page heading (large display title from the mockup) ----------
/** `title` — text, or a [plain, accent] pair. */
export function PageHead({ eyebrow, title, lead, action, crumbs }) {
  useLocaleRefresh()
  const [head, accent] = Array.isArray(title) ? title : [title, null]
  return (
    <div className="page-head page-head--stack">
      {tr(crumbs)}
      {eyebrow && <span className="eyebrow-pill">{tr(eyebrow)}</span>}
      {/* The action sits on the title row at the right edge; the lead stays
          below at full width. */}
      <div className="page-head__row">
        {/* No space after a hyphen: ru "API-" + "ключи" reads as one word */}
        <h1>{tr(head)}{accent && <>{/-$/.test(String(tr(head))) ? '' : ' '}<em>{tr(accent)}</em></>}</h1>
        {tr(action)}
      </div>
      {lead && <p>{tr(lead)}</p>}
    </div>
  )
}

// ---------- stat card ----------
/** `extra`: a small figure under the note (a sparkline, a gauge). */
export function StatCard({ icon, label, value, unit, trend, trendDir, note, tone, extra }) {
  useLocaleRefresh()
  return (
    <div className={`metric ${tone ? `metric--${tone}` : ''}`}>
      {icon && <span className="metric-ico" aria-hidden="true">{tr(icon)}</span>}
      <span className="label">{tr(label)}</span>
      <b>{rolling(tr(value))}{unit && <small>{tr(unit)}</small>}</b>
      {(trend || note) && (
        <span className="trend">
          {trend && <span className={`trend-pill ${trendDir === 'down' ? 'trend-pill--down' : trendDir === 'up' ? 'trend-pill--up' : ''}`}>{tr(trend)}</span>}
          {tr(note)}
        </span>
      )}
      {extra}
    </div>
  )
}

// ---------- icon-only copy button ----------
export function CopyIcon({ text, title }) {
  useLocaleRefresh()
  const [done, setDone] = useState(false)
  const t = useT()
  const label = done ? t('common.copied') : (title || t('common.copy'))
  const copy = async () => {
    try { await navigator.clipboard.writeText(text) } catch {
      const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select()
      try { document.execCommand('copy') } catch { /* ignore */ }
      ta.remove()
    }
    setDone(true); setTimeout(() => setDone(false), 1600)
  }
  return (
    <button type="button" className={`icon-btn ${done ? 'is-done' : ''}`} onClick={copy} title={tr(label)} aria-label={tr(label)}>
      {done
        ? <IconCheck className="ico-draw" />
        : <IconCopy />}
    </button>
  )
}

// ---------- data loading ----------
/** Loads data. With `refreshMs` it keeps refreshing itself.
 *
 * Background refreshes are SILENT — `loading` is not raised and transient
 * errors are not shown. Otherwise tables would "jump" every few seconds, or
 * a brief network blip would replace good data with an error.
 *
 * While the page is hidden (another tab, minimized window) no requests are
 * sent; on return it refreshes once immediately.
 */
export function useLoad(fn, deps = [], { refreshMs = 0 } = {}) {
  const [state, setState] = useState({ data: null, error: null, loading: true })
  const seq = useRef(0)
  const run = useCallback((silent = false) => {
    const id = ++seq.current
    if (!silent) setState((s) => ({ ...s, loading: true, error: null }))
    return fn().then(
      (data) => id === seq.current && setState({ data, error: null, loading: false }),
      (error) => id === seq.current && setState((s) => ({
        data: s.data, error: silent ? s.error : error, loading: false,
      })),
    )
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  useEffect(() => { run() }, [run])

  useEffect(() => {
    if (!refreshMs) return undefined
    const tick = () => { if (document.visibilityState === 'visible') run(true) }
    const t = setInterval(tick, refreshMs)
    document.addEventListener('visibilitychange', tick)
    return () => { clearInterval(t); document.removeEventListener('visibilitychange', tick) }
  }, [run, refreshMs])

  // `reload` may be passed straight to a button (`onClick={reload}`), in which
  // case React passes the event object — arguments are dropped on purpose so
  // it isn't read as `silent`.
  const reload = useCallback(() => run(false), [run])
  return { ...state, reload }
}

// ---------- toasts ----------
/**
 * A toast keeps how to say its message, not the words, so it follows a language
 * switch while it is on screen. Pass the caught error itself (`toast(err, 'error')`),
 * a function, or a string already translated for the current language.
 */
function toastText(message) {
  if (typeof message === 'function') return message
  if (message && typeof message.localized === 'function') return () => message.localized()
  const text = message && typeof message === 'object' ? String(message.message ?? '') : message
  const key = sourceKey(text, getLang())
  return key ? () => translate(key) : () => tr(text)
}
const ToastCtx = createContext(() => {})
export const useToast = () => useContext(ToastCtx)

export function ToastProvider({ children }) {
  useLocaleRefresh()
  const [items, setItems] = useState([])
  // A toast leaves in two steps: it plays its exit, then it is removed.
  const dismiss = useCallback((id) => {
    setItems((x) => x.map((i) => (i.id === id ? { ...i, leaving: true } : i)))
    setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), 200)
  }, [])
  const push = useCallback((message, kind = 'ok') => {
    const id = Math.random()
    const life = kind === 'error' ? 6000 : 3200
    setItems((x) => [...x, { id, text: toastText(message), kind, life }])
    setTimeout(() => dismiss(id), life)
  }, [dismiss])
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toast-area" role="status" aria-live="polite">
        {items.map((t) => (
          <div key={t.id} className={`toast ${t.kind === 'error' ? 'toast--error' : ''} ${t.leaving ? 'is-leaving' : ''}`} style={{ '--life': `${t.life}ms` }}>
            {t.kind === 'error' ? <IconAlert /> : <IconCheck className="ico-draw" />}
            <span>{t.text()}</span>
            <button type="button" onClick={() => dismiss(t.id)} aria-label={tr('Yopish')}><IconX /></button>
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  )
}

// ---------- modal ----------
export function Modal({ title, onClose, children, wide, actions }) {
  useLocaleRefresh()
  const overlayRef = useRef(null)
  useLayoutEffect(() => {
    const node = overlayRef.current
    const host = node.closest('.console') || document.body
    // checked a moment later: StrictMode runs this cleanup on an overlay that stays
    return () => queueMicrotask(() => { if (!node.isConnected) fadeOutCopy(node, host) })
  }, [])
  useEffect(() => {
    // Only the topmost modal answers Escape: a confirm dialog over a user card must not close both
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      const all = document.querySelectorAll('.overlay')
      if (all[all.length - 1] === overlayRef.current) onClose?.()
    }
    document.addEventListener('keydown', onKey)
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev }
  }, [onClose])
  return (
    <div ref={overlayRef} className="overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose?.()}>
      <div className={`modal ${wide ? 'modal--wide' : ''}`} role="dialog" aria-modal="true" aria-label={tr(title)}>
        <h2>{tr(title)}</h2>
        {children}
        {actions && <div className="modal-actions">{tr(actions)}</div>}
      </div>
    </div>
  )
}

// ---------- confirm / prompt dialogs ----------
// The browser's own confirm()/prompt() boxes are never used (owner's call 2026-12-20): they
// show the site's address as their title, ignore the theme and the interface language of the
// buttons. `const ok = await dialog.confirm(text, { okLabel, danger })` resolves true/false;
// `await dialog.prompt(text, { defaultValue })` resolves the typed text, or null when cancelled.
const DialogCtx = createContext(null)
export const useDialog = () => useContext(DialogCtx)

export function DialogProvider({ children }) {
  const [open, setOpen] = useState(null)
  const ask = useCallback((kind, message, options = {}) => new Promise((resolve) => {
    setOpen({ id: `${Date.now()}-${Math.random()}`, kind, message, ...options, resolve })
  }), [])
  const value = useRef({
    confirm: (message, options) => ask('confirm', message, options),
    prompt: (message, options) => ask('prompt', message, options),
  }).current
  const done = (result) => { open?.resolve(result); setOpen(null) }
  return (
    <DialogCtx.Provider value={value}>
      {children}
      {open && <DialogBox key={open.id} dialog={open} onDone={done} />}
    </DialogCtx.Provider>
  )
}

function DialogBox({ dialog, onDone }) {
  useLocaleRefresh()
  const prompt = dialog.kind === 'prompt'
  const [text, setText] = useState(dialog.defaultValue ?? '')
  const okRef = useRef(null)
  const inputRef = useRef(null)
  useEffect(() => {
    if (prompt) { inputRef.current?.focus(); inputRef.current?.select() } else okRef.current?.focus()
  }, [prompt])
  const cancel = () => onDone(prompt ? null : false)
  return (
    <Modal title={dialog.title ?? tr("Tasdiqlang")} onClose={cancel} actions={<>
      <button type="button" className="btn" onClick={cancel}>{dialog.cancelLabel ?? tr("Bekor qilish")}</button>
      <button ref={okRef} type="submit" form="sf-dialog" className={`btn ${dialog.danger ? 'btn--danger' : 'btn--primary'}`}>
        {dialog.okLabel ?? tr("Tasdiqlash")}
      </button>
    </>}>
      <form id="sf-dialog" className="dialog-body" onSubmit={(e) => { e.preventDefault(); onDone(prompt ? text : true) }}>
        <p className="dialog-message">{dialog.message}</p>
        {prompt && <input ref={inputRef} className="input" type={dialog.inputType || 'text'} value={text}
                          onChange={(e) => setText(e.target.value)} aria-label={dialog.title ?? tr("Tasdiqlang")} />}
      </form>
    </Modal>
  )
}

// ---------- copy button ----------
export function CopyButton({ text, label, small = true }) {
  useLocaleRefresh()
  const [done, setDone] = useState(false)
  const t = useT()
  const copy = async () => {
    try { await navigator.clipboard.writeText(text) } catch {
      const ta = document.createElement('textarea'); ta.value = text; document.body.appendChild(ta); ta.select()
      try { document.execCommand('copy') } catch { /* ignore */ }
      ta.remove()
    }
    setDone(true); setTimeout(() => setDone(false), 1600)
  }
  return <button type="button" className={`btn ${small ? 'btn--small' : ''}`} onClick={copy}>{tr(done ? t('common.copied') : (label || t('common.copy')))}</button>
}

export function CodeBlock({ code }) {
  useLocaleRefresh()
  return (
    <div className="code">
      <span className="copy"><CopyButton text={code} /></span>
      <pre><code>{code}</code></pre>
    </div>
  )
}

export function CodeTabs({ tabs }) {
  useLocaleRefresh()
  const [i, setI] = useState(0)
  return (
    <div>
      <div className="code-tabs" role="tablist">
        {tabs.map((t, k) => <button key={t.name} role="tab" aria-selected={k === i} className={`code-tab ${k === i ? 'is-on' : ''}`} onClick={() => setI(k)}>{tr(t.name)}</button>)}
      </div>
      <CodeBlock code={tabs[i].code} />
    </div>
  )
}

// ---------- empty state, error, pagination ----------
export function Empty({ title, children }) {
  useLocaleRefresh()
  return <div className="empty"><b>{tr(title)}</b>{children}</div>
}

export function ErrorNote({ error, retry }) {
  useLocaleRefresh()
  const t = useT()
  if (!error) return null
  return (
    <div className="alert alert--error" role="alert">
      {typeof error.localized === 'function' ? error.localized() : tr(error.message)} {retry && <button className="btn btn--link" onClick={retry}>{t('common.retry')}</button>}
    </div>
  )
}

/** The site's loader: the logo's own spark, breathing inside its tile.
 *
 *  It fades in after a short delay (see `.brand-loader` in styles.css), so a page
 *  whose code arrives quickly never flashes a loader at all. `full` centres it in the
 *  viewport for the very first load, before any layout exists. */
export function BrandLoader({ label, full = false }) {
  const t = useT()
  return (
    <div className={`brand-loader${full ? ' brand-loader--full' : ''}`} role="status" aria-live="polite">
      <span className="brand-loader__mark" aria-hidden="true">
        <svg viewBox="0 0 32 32">
          <rect width="32" height="32" rx="8" className="brand-loader__tile" />
          <path className="brand-loader__spark" d="M16 7c1 5 4 8 9 9-5 1-8 4-9 9-1-5-4-8-9-9 5-1 8-4 9-9z" />
        </svg>
      </span>
      <span className="brand-loader__label">{label || t('Yuklanmoqda')}</span>
    </div>
  )
}

export function Loading({ rows = 3 }) {
  useLocaleRefresh()
  return <div style={{ display: 'grid', gap: 14 }} aria-busy="true">{Array.from({ length: rows }).map((_, i) => <div key={i} className="skeleton" style={{ width: `${88 - i * 14}%`, height: 18 }} />)}</div>
}

export function Pager({ total, limit, offset, onChange }) {
  useLocaleRefresh()
  const t = useT()
  if (total <= limit) return null
  const from = offset + 1, to = Math.min(offset + limit, total)
  return (
    <div className="pager">
      <span>{tr(from)}-{tr(to)} / {tr(total)}</span>
      <div>
        <button className="btn btn--small" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))}>{t('common.prev')}</button>
        <button className="btn btn--small" disabled={to >= total} onClick={() => onChange(offset + limit)}>{t('common.next')}</button>
      </div>
    </div>
  )
}

export function Status({ online, state }) {
  useLocaleRefresh()
  const t = useT()
  if (state === 'degraded') {
    return (
      <span className="status-line">
        <span className="dot dot--warn" />
        {tr("Qisman ishlayapti: ayrim modellar zaxira rejimida")}
      </span>
    )
  }
  return (
    <span className="status-line">
      <span className={`dot ${online ? 'dot--on' : 'dot--off'}`} />
      {tr(online ? t('status.online') : t('status.offline'))}
    </span>
  )
}

// Admin only: the three internal layers (tiers.py). Never shown on public pages.
const TIER_TEXT = { up: 'ishlayapti', partial: 'qisman', down: "o'chiq", off: 'sozlanmagan', unknown: "noma'lum" }
export function TierStatus({ tiers }) {
  useLocaleRefresh()
  if (!tiers) return null
  const dot = (s) => (s === 'up' ? 'dot--on' : s === 'partial' || s === 'unknown' ? 'dot--warn' : 'dot--off')
  const rows = [
    // Short codes only: the page can end up on a screenshot (owner's call). GPU, BK = browser cluster,
    // OR = the background router, GP = the key pool.
    ['Tier 1', tiers.tier1?.state, 'GPU'],
    ['Tier 2', tiers.tier2?.state, tiers.tier2?.total ? `BK ${tiers.tier2.up}/${tiers.tier2.total}` : 'BK'],
    ['Tier 3', tiers.tier3?.state, `OR${tiers.tier3?.gp ? ' + GP' : ''}`],
  ]
  return (
    <span className="tier-line">
      {rows.map(([name, s, what]) => (
        <span className="status-line" key={name} title={what}>
          <span className={`dot ${dot(s)}`} />
          <b>{name}</b>&nbsp;{tr(TIER_TEXT[s] || TIER_TEXT.unknown)}&nbsp;<span className="dim small">· {what}</span>
        </span>
      ))}
    </span>
  )
}
