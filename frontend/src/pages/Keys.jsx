import { translateText as tr, useLang as useLocaleRefresh, getCurrency, getUsdRate } from '../i18n/index.jsx'
import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth, useSite } from '../auth.js'
import { apiOrigin } from '../site.js'
import { CodeBlock, CopyButton, CopyIcon, Empty, ErrorNote, Loading, Modal, PageHead, useLoad, useToast } from '../components/ui.jsx'
import { IconCheck, IconClock, IconLayers, IconLink, IconPlus, IconShield, IconZap } from '../components/icons.jsx'
import { fmtAgo, fmtDateTime, fmtSom, inputToMicro, microToInput, MICRO } from '../format.js'
import { LevelSelect, levelShort } from '../reasoning.jsx'
import { useT } from '../i18n/index.jsx'

// Ready-made monthly limits in the currency the user views: one tap fills the field.
// The server keeps so'm; dollars are converted at the day's rate (format.js inputToMicro).
const LIMIT_PRESETS = { uzs: [50_000, 100_000, 250_000, 500_000, 1_000_000], usd: [5, 10, 25, 50, 100] }
const limitUnit = (t) => (getCurrency() === 'usd' ? '$' : t('common.som'))

function LimitPresets({ value, onPick }) {
  const t = useT()
  const usd = getCurrency() === 'usd'
  const fmt = (n) => (usd ? `$${n}` : n.toLocaleString('ru-RU').replace(/ /g, ' '))
  return (
    <div className="chips limit-presets" role="group" aria-label={t('keys.limit', { unit: limitUnit(t) })}>
      {LIMIT_PRESETS[usd ? 'usd' : 'uzs'].map((n) => (
        <button key={n} type="button" className={`chip ${String(value) === String(n) ? 'is-on' : ''}`} onClick={() => onPick(String(n))}>{fmt(n)}</button>
      ))}
      <button type="button" className={`chip ${value === '' ? 'is-on' : ''}`} onClick={() => onPick('')}>{t('keys.unlimited')}</button>
    </div>
  )
}

/** The monthly-limit field, typed in the viewed currency. Switching the currency while the
 * form is open converts what was typed, so the amount stays the same. */
function useLimitField(initialMicro) {
  useLocaleRefresh()
  const unit = getCurrency()
  const [field, setField] = useState(() => ({ text: microToInput(initialMicro), unit }))
  useEffect(() => {
    setField((f) => {
      if (f.unit === unit) return f
      if (f.text === '') return { ...f, unit }
      const n = Number(String(f.text).replace(',', '.')) || 0
      const micro = f.unit === 'usd' ? n * getUsdRate() * MICRO : n * MICRO
      return { text: microToInput(micro), unit }
    })
  }, [unit])
  const set = (text) => setField({ text, unit })
  return [field.text, set, () => (field.text === '' ? null : inputToMicro(field.text))]
}

/** In dollars, what the limit is in so'm (the server keeps so'm). */
function LimitInSom({ micro }) {
  useLocaleRefresh()
  if (getCurrency() !== 'usd' || !micro) return null
  const som = fmtSom(micro, { currency: 'uzs' })
  return <span className="hint">{tr("Hisob so'mda: {v0}", { v0: som })}</span>
}

function KeyReveal({ item }) {
  useLocaleRefresh()
  // The key is also kept encrypted (see security.encrypt_secret), so its owner can read
  // it back instead of having to revoke and re-issue after losing the one copy they saw.
  const t = useT()
  const toast = useToast()
  const [full, setFull] = useState('')
  const [busy, setBusy] = useState(false)
  const masked = `${item.prefix}${'•'.repeat(14)}${item.last4}`

  async function show() {
    if (full) { setFull(''); return }
    setBusy(true)
    try {
      const { key } = await api.get(`/portal/keys/${item.id}/reveal`)
      if (key) setFull(key)
      else toast(t('keys.revealNone'))      // made before this existed, or no SF_KEY_SECRET
    } catch (e) {
      toast(e.message ? e : t('keys.revealNone'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="copy-row">
        <div className="who"><b className="mono">{tr(full || masked)}</b></div>
        {full && <CopyIcon text={full} title={t('keys.apiKey')} />}
      </div>
      <div className="hstack" style={{ gap: 8, marginTop: 8 }}>
        <button className="btn btn--small" onClick={show} disabled={busy}>
          {tr(full ? t('keys.hide') : t('keys.reveal'))}
        </button>
      </div>
      <span className="dim small" style={{ marginTop: 6, display: 'block' }}>
        {t('keys.onceNote')}
      </span>
    </>
  )
}

function CreateKey({ onClose, onDone }) {
  useLocaleRefresh()
  const { freeMode } = useAuth()
  const t = useT()
  const [name, setName] = useState('')
  const [limit, setLimit, limitMicro] = useLimitField(null)
  const [effort, setEffort] = useState('inherit')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [created, setCreated] = useState(null)
  const [copied, setCopied] = useState(false)
  const origin = apiOrigin(useSite())

  const submit = async (e) => {
    e.preventDefault(); setBusy(true); setError('')
    try {
      const r = await api.post('/portal/keys', { name, monthly_limit: limit ? limitMicro() : null, reasoning_effort: effort })
      setCreated(r.key); onDone()
      // Copy it right away, so the key is not lost if the window is closed by mistake.
      // A browser may refuse without a fresh click; the copy button below still works then.
      try { await navigator.clipboard.writeText(r.key); setCopied(true) } catch { /* copy button stays */ }
    } catch (err) { setError(err.message) } finally { setBusy(false) }
  }

  if (created) {
    return (
      <Modal title={t('keys.readyTitle')} onClose={onClose} actions={<button className="btn btn--primary" onClick={onClose}>{t('keys.savedClose')}</button>}>
        {copied && <div className="alert alert--ok" role="status">{tr("Kalit buferga nusxalandi. Uni xavfsiz joyga saqlang.")}</div>}
        <div className="alert alert--warn">{t('keys.readyWarn')}</div>
        <div className="keybox"><code>{created}</code><CopyButton text={created} small={false} /></div>
        <CodeBlock code={`curl ${origin}/v1/models \\\n  -H "Authorization: Bearer ${created}"`} />
      </Modal>
    )
  }
  return (
    <Modal title={t('keys.newTitle')} onClose={onClose} actions={<>
      <button className="btn" onClick={onClose}>{t('common.cancel')}</button>
      <button className="btn btn--primary" form="create-key" disabled={busy || !name.trim()}>{tr(busy ? t('keys.creating') : t('keys.create'))}</button>
    </>}>
      <form id="create-key" className="form" onSubmit={submit}>
        {error && <div className="alert alert--error" role="alert">{tr(error)}</div>}
        <label className="field">{t('keys.name')}
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder={t('keys.namePh')} maxLength={60} autoFocus required />
          <span className="hint">{t('keys.nameHint')}</span>
        </label>
        {!freeMode && (
          <label className="field">{t('keys.limitOptional', { unit: limitUnit(t) })}
            <input className="input" type="number" min="0" step={getCurrency() === 'usd' ? '0.01' : '1'} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} placeholder={t('keys.unlimited')} />
            <LimitPresets value={limit} onPick={setLimit} />
            <LimitInSom micro={limit ? limitMicro() : 0} />
            <span className="hint">{t('keys.limitHint')}</span>
          </label>
        )}
        <label className="field">{t('keys.reasoning')}
          <LevelSelect value={effort} onChange={setEffort} />
          <span className="hint">{t('keys.reasoningHint')}</span>
        </label>
      </form>
    </Modal>
  )
}

function EditKey({ item, onClose, onDone }) {
  useLocaleRefresh()
  const { freeMode } = useAuth()
  const toast = useToast()
  const t = useT()
  const [name, setName] = useState(item.name)
  const [limit, setLimit, limitMicro] = useLimitField(item.monthly_limit)
  const [effort, setEffort] = useState(item.reasoning_effort || 'inherit')
  const [busy, setBusy] = useState(false)
  const save = async (e) => {
    e.preventDefault(); setBusy(true)
    try {
      await api.patch(`/portal/keys/${item.id}`, { name, monthly_limit: limit === '' ? null : limitMicro(), clear_monthly_limit: limit === '', reasoning_effort: effort })
      toast(t('common.saved')); onDone(); onClose()
    } catch (err) { toast(err, 'error') } finally { setBusy(false) }
  }
  return (
    <Modal title={t('keys.editTitle')} onClose={onClose} actions={<>
      <button className="btn" onClick={onClose}>{t('common.cancel')}</button>
      <button className="btn btn--primary" form="edit-key" disabled={busy}>{t('common.save')}</button>
    </>}>
      <form id="edit-key" className="form" onSubmit={save}>
        <label className="field">{t('keys.name')}<input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={60} required /></label>
        {!freeMode && (
          <label className="field">{t('keys.limit', { unit: limitUnit(t) })}
            <input className="input" type="number" min="0" step={getCurrency() === 'usd' ? '0.01' : '1'} inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} placeholder={t('keys.unlimited')} />
            <LimitPresets value={limit} onPick={setLimit} />
            <LimitInSom micro={limit ? limitMicro() : 0} />
          </label>
        )}
        <label className="field">{t('keys.reasoning')}
          <LevelSelect value={effort} onChange={setEffort} />
          <span className="hint">{t('keys.reasoningHint')}</span>
        </label>
      </form>
    </Modal>
  )
}

export default function Keys() {
  useLocaleRefresh()
  const { freeMode } = useAuth()
  const site = useSite()
  const toast = useToast()
  const t = useT()
  const { data, error, loading, reload } = useLoad(() => api.get('/portal/keys'), [])
  // `?new=1` (the quick search) opens the form; the address is cleaned so a reload does not
  const [params, setParams] = useSearchParams()
  const [creating, setCreating] = useState(false)
  const asked = params.get('new') === '1'
  useEffect(() => { if (asked) { setCreating(true); setParams({}, { replace: true }) } }, [asked, setParams])
  const [editing, setEditing] = useState(null)
  const [revoking, setRevoking] = useState(null)

  const revoke = async () => {
    try { await api.post(`/portal/keys/${revoking.id}/revoke`); toast(t('keys.revokedToast')); reload() }
    catch (err) { toast(err, 'error') }
    setRevoking(null)
  }
  const items = data?.items || []
  const active = items.filter((k) => k.status === 'active')
  const revoked = items.filter((k) => k.status !== 'active')
  const baseUrl = `${apiOrigin(site)}/v1`

  return (
    <>
      <PageHead
        eyebrow={t('keys.eyebrow')}
        title={[t('keys.title1'), t('keys.title2')]}
        lead={t('keys.lead')}
        action={<button className="btn btn--primary btn--large" onClick={() => setCreating(true)}><IconPlus /> {t('keys.new')}</button>}
      />
      <ErrorNote error={error} retry={reload} />
      {loading && !data && <Loading />}
      {data && active.length === 0 && (
        <Empty title={t('keys.emptyTitle')}><span>{t('keys.emptyText')}</span><button className="btn btn--primary" onClick={() => setCreating(true)}>{t('keys.createFirst')}</button></Empty>
      )}

      {active.map((k) => {
        const used = k.monthly_limit ? Math.min(100, Math.round((k.month_spent / k.monthly_limit) * 100)) : null
        return (
          <section className="panel key-card" key={k.id}>
            <div className="panel-head">
              <div className="panel-head__t">
                <div className="hstack" style={{ gap: 10 }}>
                  <h2>{tr(k.name)}</h2>
                  <span className="tag tag--ok"><IconCheck /> {t('keys.active')}</span>
                  {k.free && <span className="tag tag--warn">{t('keys.freeTag')}</span>}
                </div>
                <p>
                  {t('keys.reasoningShort', { level: k.reasoning_effort === 'inherit' ? t('keys.inherit') : levelShort(t, k.reasoning_effort) })}
                  {tr(k.created_at ? <> &middot; {t('keys.createdAt', { date: fmtDateTime(k.created_at) })}</> : null)}
                </p>
              </div>
              <div className="hstack" style={{ gap: 8 }}>
                <button className="btn btn--small" onClick={() => setEditing(k)}>{t('keys.edit')}</button>
                <button className="btn btn--small btn--danger" onClick={() => setRevoking(k)}>{t('keys.revoke')}</button>
              </div>
            </div>

            <div className="key-grid">
              <div className="mini-card">
                <span className="mini-card__label">{t('keys.apiKey')}</span>
                <KeyReveal item={k} />
              </div>
              {!freeMode && (
                <div className="mini-card mini-card--mint">
                  <div className="hstack" style={{ gap: 12, flexWrap: 'nowrap' }}>
                    <span className="ico-chip"><IconZap /></span>
                    <div className="who">
                      <span className="mini-card__label">{t('keys.monthSpent')}</span>
                      <b className="mini-card__fig">{fmtSom(k.month_spent)}</b>
                      {k.monthly_limit != null && <span className="dim small">{t('keys.limitValue', { amount: fmtSom(k.monthly_limit) })}</span>}
                    </div>
                  </div>
                </div>
              )}
              <div className="mini-card mini-card--mint">
                <div className="hstack" style={{ gap: 12, flexWrap: 'nowrap' }}>
                  <span className="ico-chip"><IconClock /></span>
                  <div className="who">
                    <span className="mini-card__label">{t('keys.lastRequest')}</span>
                    <b className="mini-card__fig">{fmtAgo(k.last_used_at)}</b>
                    {tr(k.last_used_at ? <span className="dim small">{fmtDateTime(k.last_used_at)}</span> : null)}
                  </div>
                </div>
              </div>
            </div>

            <div className="key-grid key-grid--3">
              <div className="mini-card">
                <span className="mini-card__head"><span className="ico-chip ico-chip--sm"><IconShield /></span> {t('keys.permissions')}</span>
                <div className="hstack" style={{ gap: 7 }}>
                  <span className="tag">{t('keys.permChat')}</span><span className="tag">{t('keys.permModels')}</span><span className="tag">{t('keys.permStreaming')}</span><span className="tag">{t('keys.permFiles')}</span>
                </div>
              </div>
              <div className="mini-card">
                <span className="mini-card__head"><span className="ico-chip ico-chip--sm"><IconLayers /></span> {t('keys.usageLimit')}</span>
                {k.monthly_limit != null ? (
                  <div className="meter">
                    <b className="mini-card__fig">{t('keys.perMonth', { amount: fmtSom(k.monthly_limit) })}</b>
                    <span className="track"><span className="fill" style={{ width: `${used}%` }} /></span>
                    <span className="ends"><span>{fmtSom(k.month_spent)}</span><span>{tr(used)}%</span></span>
                  </div>
                ) : (
                  <>
                    <b className="mini-card__fig">{t('keys.unlimited')}</b>
                    <span className="dim small">{tr(k.rpm_limit ? t('keys.rpm', { n: k.rpm_limit }) : t('keys.rpmDefault'))}</span>
                  </>
                )}
              </div>
              <div className="mini-card">
                <span className="mini-card__head"><span className="ico-chip ico-chip--sm"><IconLink /></span> {t('keys.baseUrl')}</span>
                <div className="copy-row">
                  <div className="who"><b className="mono">{tr(baseUrl)}</b></div>
                  <CopyIcon text={baseUrl} title={t('keys.copyUrl')} />
                </div>
              </div>
            </div>
          </section>
        )
      })}

      {revoked.length > 0 && (
        <section className="panel block">
          <div className="panel-head">
            <div className="panel-head__t">
              <h2>{t('keys.revokedTitle')}</h2>
              <p>{t('keys.revokedLead')}</p>
            </div>
          </div>
          <div className="table-wrap"><table className="table">
            <thead><tr><th>{t('keys.name')}</th><th>{t('keys.colKey')}</th><th>{t('keys.colRevoked')}</th><th>{t('keys.colStatus')}</th></tr></thead>
            <tbody>
              {revoked.map((k) => (
                <tr key={k.id}>
                  <td><b>{tr(k.name)}</b></td>
                  <td><code className="dim">{k.prefix}...{k.last4}</code></td>
                  <td className="muted nowrap">{fmtAgo(k.revoked_at)}</td>
                  <td><span className="tag tag--bad"><i className="req-dot" />{t('keys.revokedTag')}</span></td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </section>
      )}

      {creating && <CreateKey onClose={() => setCreating(false)} onDone={reload} />}
      {editing && <EditKey item={editing} onClose={() => setEditing(null)} onDone={reload} />}
      {revoking && (
        <Modal title={t('keys.revokeTitle')} onClose={() => setRevoking(null)} actions={<>
          <button className="btn" onClick={() => setRevoking(null)}>{t('common.no')}</button>
          <button className="btn btn--danger" onClick={revoke}>{t('keys.revokeConfirm')}</button>
        </>}>
          <p className="muted">{t('keys.revokeText', { name: revoking.name })}</p>
        </Modal>
      )}
    </>
  )
}
