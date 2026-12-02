// The bell in the console top bar: how many notifications are unread, and the list
// itself when opened. Opening the list marks what it shows as read; those items keep
// their "new" look until the list is closed, so the reader still sees what was new.
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { api } from '../api.js'
import { fmtAgo } from '../format.js'
import { useLang, useT } from '../i18n/index.jsx'
import { IconBell, IconCoins, IconInfo, IconSparkles } from './icons.jsx'
import './notifications.css'

const POLL_MS = 60_000

export const NOTIFY_KINDS = [
  { id: 'new_model', Icon: IconSparkles },
  { id: 'news', Icon: IconInfo },
  { id: 'price_change', Icon: IconCoins },
]
const kindOf = (id) => NOTIFY_KINDS.find((k) => k.id === id) || NOTIFY_KINDS[1]

/** Title and text in the reader's language; when the admin left that language empty,
 *  the first other language that has a title (Uzbek, then Russian, then English). */
export function notifyText(item, lang) {
  const order = [lang, 'uz', 'ru', 'en']
  const pick = order.find((l) => (item.title?.[l] || '').trim()) || lang
  return { title: item.title?.[pick] || '', body: item.body?.[pick] || '' }
}

export function NotifyItem({ item, lang, fresh }) {
  const t = useT()
  const { Icon } = kindOf(item.kind)
  const { title, body } = notifyText(item, lang)
  return (
    <article className={`nitem nitem--${item.kind} ${fresh ? 'is-new' : ''}`}>
      <span className="nitem-ico" aria-hidden="true"><Icon /></span>
      <div className="nitem-main">
        <div className="nitem-meta">
          <span className="nitem-kind">{t(`notify.kind.${item.kind}`)}</span>
          <span className="nitem-time">{item.created_at ? fmtAgo(item.created_at) : ''}</span>
          {fresh && <span className="nitem-dot" title={t('notify.new')} />}
        </div>
        <h3 className="nitem-title">{title}</h3>
        {body && <p className="nitem-body">{body}</p>}
      </div>
    </article>
  )
}

export default function NotificationBell() {
  const t = useT()
  const { lang } = useLang()
  const [open, setOpen] = useState(false)
  const [unread, setUnread] = useState(0)
  const [list, setList] = useState(null) // {items, fresh: Set} while open
  const [error, setError] = useState(false)
  const ref = useRef(null)
  const { pathname } = useLocation()

  const poll = useCallback(() => api.get('/portal/account/notifications/unread')
    .then((r) => setUnread(r.unread)).catch(() => {}), [])

  useEffect(() => {
    poll()
    const id = setInterval(() => { if (!document.hidden) poll() }, POLL_MS)
    const onVisible = () => { if (!document.hidden) poll() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [poll])

  useEffect(() => { setOpen(false) }, [pathname])

  useEffect(() => {
    if (!open) { setList(null); return undefined }
    let alive = true
    setError(false)
    api.get('/portal/account/notifications').then((r) => {
      if (!alive) return
      const fresh = new Set(r.items.filter((i) => !i.read).map((i) => i.id))
      setList({ items: r.items, fresh })
      if (fresh.size) {
        api.post('/portal/account/notifications/read', { ids: [...fresh] })
          .then((x) => alive && setUnread(x.unread)).catch(() => {})
      } else setUnread(r.unread)
    }).catch(() => alive && setError(true))
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    const onClick = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onClick)
    return () => {
      alive = false
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onClick)
    }
  }, [open])

  const label = unread > 0 ? t('notify.openUnread', { n: unread }) : t('notify.title')
  return (
    <div className="nbell" ref={ref}>
      <button type="button" className="nbell-btn" aria-haspopup="dialog" aria-expanded={open}
        aria-label={label} title={label} onClick={() => setOpen((v) => !v)}>
        <IconBell />
        {unread > 0 && <span className="nbell-count" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}
      </button>
      {open && (
        <div className="nbell-pop" role="dialog" aria-label={t('notify.title')}>
          <div className="nbell-head">
            <h2>{t('notify.title')}</h2>
            {list && list.fresh.size > 0 && <span className="nbell-newcount">{t('notify.newCount', { n: list.fresh.size })}</span>}
          </div>
          <div className="nbell-list">
            {error && <p className="nbell-note">{t('notify.loadError')}</p>}
            {!list && !error && (
              <div className="nbell-skel" aria-busy="true">
                {[0, 1].map((i) => <div key={i} className="skeleton" style={{ height: 54 }} />)}
              </div>
            )}
            {list && list.items.length === 0 && (
              <div className="nbell-empty">
                <span className="nbell-empty__ico" aria-hidden="true"><IconBell /></span>
                <b>{t('notify.empty')}</b>
                <span>{t('notify.emptyHint')}</span>
              </div>
            )}
            {list && list.items.map((item) => (
              <NotifyItem key={item.id} item={item} lang={lang} fresh={list.fresh.has(item.id)} />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
