// Admin: write a notification in three languages and send it to everyone or to chosen
// accounts; below, what was sent, how many read it, and a way to take it back.
import { useMemo, useState } from 'react'
import { api } from '../../api.js'
import { NOTIFY_KINDS, NotifyItem, notifyText } from '../../components/NotificationBell.jsx'
import { IconSend, IconUsers, IconX } from '../../components/icons.jsx'
import { Empty, ErrorNote, Loading, Modal, PageHead, useLoad, useToast } from '../../components/ui.jsx'
import { fmtDateTime } from '../../format.js'
import { useLang, useT } from '../../i18n/index.jsx'
import '../../components/notifications.css'

const LANGS = ['uz', 'ru', 'en']
const TITLE_MAX = 140
const BODY_MAX = 2000
const EMPTY = { uz: '', ru: '', en: '' }

const splitEmails = (s) => [...new Set(s.split(/[\s,;]+/).map((e) => e.trim().toLowerCase()).filter(Boolean))]

function Compose({ onSent }) {
  const t = useT()
  const { lang } = useLang()
  const toast = useToast()
  const [kind, setKind] = useState('new_model')
  const [audience, setAudience] = useState('all')
  const [emails, setEmails] = useState('')
  const [title, setTitle] = useState(EMPTY)
  const [body, setBody] = useState(EMPTY)
  const [tab, setTab] = useState(lang)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [problem, setProblem] = useState('')

  const filled = (l) => Boolean(title[l].trim())
  const preview = useMemo(() => ({ id: 0, kind, title, body, created_at: 0 }), [kind, title, body])
  const hasPreview = Boolean(notifyText(preview, tab).title.trim())

  const check = () => {
    if (!LANGS.some(filled)) return t('notify.admin.needTitle')
    const orphan = LANGS.find((l) => body[l].trim() && !title[l].trim())
    if (orphan) return t('notify.admin.missingTitle', { lang: orphan.toUpperCase() })
    if (audience === 'users' && splitEmails(emails).length === 0) return t('notify.admin.needEmails')
    return ''
  }

  const submit = (e) => {
    e.preventDefault()
    const p = check()
    setProblem(p)
    if (!p) setConfirm(true)
  }

  const send = async () => {
    setBusy(true)
    try {
      await api.post('/portal/admin/notifications', {
        kind, title, body, audience, emails: audience === 'users' ? splitEmails(emails) : [],
      })
      toast(t('notify.admin.sent'))
      setTitle(EMPTY); setBody(EMPTY); setEmails(''); setConfirm(false); setProblem('')
      onSent()
    } catch (err) {
      setConfirm(false); setProblem(err.message)
    } finally { setBusy(false) }
  }

  const recipients = audience === 'users' ? splitEmails(emails).length : 0
  return (
    <form className="panel ncompose" onSubmit={submit} noValidate>
      <div className="panel-head"><h2>{t('notify.admin.compose')}</h2></div>

      <div className="ncompose-grid">
        <div className="ncompose-fields">
          <fieldset className="nfield">
            <legend>{t('notify.admin.kind')}</legend>
            <div className="nkinds" role="radiogroup">
              {NOTIFY_KINDS.map(({ id, Icon }) => (
                <button key={id} type="button" role="radio" aria-checked={kind === id}
                  className={`nkind nkind--${id} ${kind === id ? 'is-on' : ''}`} onClick={() => setKind(id)}>
                  <Icon /> <span>{t(`notify.kind.${id}`)}</span>
                </button>
              ))}
            </div>
          </fieldset>

          <fieldset className="nfield">
            <legend>{t('notify.admin.audience')}</legend>
            <div className="seg" role="radiogroup">
              <button type="button" role="radio" aria-checked={audience === 'all'} className={audience === 'all' ? 'is-on' : ''}
                onClick={() => setAudience('all')}>{t('notify.admin.all')}</button>
              <button type="button" role="radio" aria-checked={audience === 'users'} className={audience === 'users' ? 'is-on' : ''}
                onClick={() => setAudience('users')}>{t('notify.admin.users')}</button>
            </div>
            {audience === 'users' && (
              <label className="field">
                {t('notify.admin.emails')}
                <textarea className="input" rows={3} value={emails} onChange={(e) => setEmails(e.target.value)}
                  placeholder="name@example.com" spellCheck={false} />
                <span className="hint">{t('notify.admin.emailsHint')}</span>
              </label>
            )}
          </fieldset>

          <fieldset className="nfield">
            <legend>{t('notify.admin.text')}</legend>
            <div className="nlangs" role="tablist">
              {LANGS.map((l) => (
                <button key={l} type="button" role="tab" aria-selected={tab === l}
                  className={`nlang ${tab === l ? 'is-on' : ''}`} onClick={() => setTab(l)}>
                  {l.toUpperCase()}
                  {filled(l) && <span className="nlang-dot" title={t('notify.admin.filled')} />}
                </button>
              ))}
            </div>
            <label className="field">
              {t('notify.admin.titleField')}
              <input className="input" value={title[tab]} maxLength={TITLE_MAX} lang={tab}
                onChange={(e) => setTitle({ ...title, [tab]: e.target.value })} />
            </label>
            <label className="field">
              {t('notify.admin.bodyField')}
              <textarea className="input" rows={5} value={body[tab]} maxLength={BODY_MAX} lang={tab}
                onChange={(e) => setBody({ ...body, [tab]: e.target.value })} />
              <span className="hint ncount">{body[tab].length} / {BODY_MAX}</span>
            </label>
            <p className="hint">{t('notify.admin.langHint')}</p>
          </fieldset>
        </div>

        <aside className="ncompose-preview">
          <span className="nfield-t">{t('notify.admin.preview')} · {tab.toUpperCase()}</span>
          <div className="npreview">
            {hasPreview
              ? <NotifyItem item={preview} lang={tab} fresh />
              : <p className="nbell-note">{t('notify.admin.previewEmpty')}</p>}
          </div>
        </aside>
      </div>

      {problem && <div className="alert alert--error" role="alert">{problem}</div>}
      <div className="ncompose-foot">
        <span className="hint">
          {audience === 'all' ? t('notify.admin.toAllHint') : t('notify.admin.toUsers', { n: recipients })}
        </span>
        <button className="btn btn--primary" disabled={busy}><IconSend /> {t('notify.admin.send')}</button>
      </div>

      {confirm && (
        <Modal title={t('notify.admin.confirmTitle')} onClose={() => setConfirm(false)} actions={<>
          <button type="button" className="btn" onClick={() => setConfirm(false)}>{t('common.cancel')}</button>
          <button type="button" className="btn btn--primary" disabled={busy} onClick={send}>{t('notify.admin.send')}</button>
        </>}>
          <p className="muted">
            {audience === 'all' ? t('notify.admin.confirmAll') : t('notify.admin.confirmUsers', { n: recipients })}
          </p>
        </Modal>
      )}
    </form>
  )
}

function Sent({ items, onChange }) {
  const t = useT()
  const { lang } = useLang()
  const toast = useToast()
  const [del, setDel] = useState(null)
  const [busy, setBusy] = useState(false)
  const remove = async () => {
    setBusy(true)
    try {
      await api.del(`/portal/admin/notifications/${del.id}`)
      toast(t('notify.admin.deleted')); setDel(null); onChange()
    } catch (err) { toast(err.message, 'error') } finally { setBusy(false) }
  }
  if (items.length === 0) return <Empty title={t('notify.admin.history')}>{t('notify.admin.none')}</Empty>
  return (
    <section className="panel">
      <div className="panel-head"><h2>{t('notify.admin.history')}</h2></div>
      <ul className="nsent">
        {items.map((n) => {
          const { title } = notifyText(n, lang)
          return (
            <li key={n.id} className="nsent-row">
              <div className="nsent-main">
                <div className="nsent-meta">
                  <span className={`nsent-kind nsent-kind--${n.kind}`}>{t(`notify.kind.${n.kind}`)}</span>
                  <span>{fmtDateTime(n.created_at)}</span>
                  <span className="nsent-langs">{LANGS.filter((l) => n.title[l]).map((l) => l.toUpperCase()).join(' · ')}</span>
                </div>
                <b className="nsent-title">{title}</b>
                {n.audience === 'users' && n.targets.length > 0 && (
                  <span className="nsent-targets">{n.targets.join(', ')}{n.target_count > n.targets.length ? ' …' : ''}</span>
                )}
              </div>
              <div className="nsent-stats">
                <span className="nsent-aud"><IconUsers />
                  {n.audience === 'all' ? t('notify.admin.toAll') : t('notify.admin.toUsersShort', { n: n.target_count })}</span>
                <span className="nsent-reads">{t('notify.admin.reads', { n: n.read_count })}</span>
              </div>
              <button type="button" className="btn btn--small btn--danger nsent-del" onClick={() => setDel(n)}
                aria-label={t('notify.admin.delete')} title={t('notify.admin.delete')}>
                <IconX /> <span>{t('notify.admin.delete')}</span>
              </button>
            </li>
          )
        })}
      </ul>
      {del && (
        <Modal title={t('notify.admin.delete')} onClose={() => setDel(null)} actions={<>
          <button type="button" className="btn" onClick={() => setDel(null)}>{t('common.cancel')}</button>
          <button type="button" className="btn btn--danger" disabled={busy} onClick={remove}>{t('notify.admin.delete')}</button>
        </>}>
          <p className="muted">{t('notify.admin.confirmDelete')}</p>
          <p><b>{notifyText(del, lang).title}</b></p>
        </Modal>
      )}
    </section>
  )
}

export default function AdminNotifications() {
  const t = useT()
  const { data, error, reload } = useLoad(() => api.get('/portal/admin/notifications'), [])
  return (
    <>
      <PageHead title={t('notify.admin.title')} lead={t('notify.admin.lead')} />
      <Compose onSent={reload} />
      <div style={{ height: 20 }} />
      <ErrorNote error={error} retry={reload} />
      {!data && !error && <Loading />}
      {data && <Sent items={data.items} onChange={reload} />}
    </>
  )
}
