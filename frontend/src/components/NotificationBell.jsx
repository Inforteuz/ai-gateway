// The bell in the console top bar: how many notifications are unread, and the list
// itself when opened. Opening the list marks what it shows as read; those items keep
// their "new" look until the list is closed, so the reader still sees what was new.
import { useCallback, useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { api } from '../api.js'
import { getNotificationPage, markNotificationsRead } from './notificationFeed.js'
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
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const ref = useRef(null)
  const session = useRef(null)
  const { pathname } = useLocation()

  const poll = useCallback(() => {
    const current = session.current
    if (current) return
    return api.get('/portal/account/notifications/unread')
      .then((r) => { if (!session.current) setUnread(r.unread) }).catch(() => {})
  }, [])

  useEffect(() => {
    poll()
    const id = setInterval(() => { if (!document.hidden) poll() }, POLL_MS)
    const onVisible = () => { if (!document.hidden) poll() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [poll])

  useEffect(() => { setOpen(false) }, [pathname])

  const perform = useCallback(async (current, operation) => {
    if (!current || current !== session.current || current.busy) return
    const alive = () => current === session.current
    current.busy = true
    setBusy(true)
    setError(null)
    try {
      await operation(alive)
    } finally {
      current.busy = false
      if (alive()) setBusy(false)
    }
  }, [])

  const load = useCallback((current, cursor) => perform(current, async (alive) => {
    let page
    try {
      page = await getNotificationPage(api, cursor)
    } catch {
      if (alive()) setError('load')
      return
    }
    if (!alive()) return
    setList((previous) => ({
      items: cursor ? [...previous.items, ...page.items] : page.items,
      fresh: new Set(cursor ? [...previous.fresh, ...page.fresh] : page.fresh),
      cursor: page.cursor,
    }))
    setUnread(page.unread)
    if (page.fresh.length) {
      try {
        const result = await markNotificationsRead(api, page.fresh)
        if (alive()) setUnread(result.unread)
      } catch {
        if (alive()) setError('read')
      }
    }
  }), [perform])

  function markAll() {
    return perform(session.current, async (alive) => {
      try {
        const result = await markNotificationsRead(api)
        if (alive()) {
          setUnread(result.unread)
          setList((previous) => previous && { ...previous, fresh: new Set() })
        }
      } catch {
        if (alive()) setError('read')
      }
    })
  }

  useEffect(() => {
    if (!open) return undefined
    const current = { busy: false }
    session.current = current
    setList(null)
    load(current)
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    const onClick = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onClick)
    return () => {
      session.current = null
      poll()
      document.removeEventListener('keydown', onKey)
      document.removeEventListener('mousedown', onClick)
    }
  }, [open, load, poll])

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
            {error && <p className="nbell-note" role="status">{t(`notify.${error}Error`)}</p>}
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
          {(unread > 0 || list?.cursor || error === 'load') && (
            <div className="nbell-actions">
              {(list?.cursor || error === 'load') && (
                <button className="btn btn--small" type="button" disabled={busy}
                  onClick={() => load(session.current, list?.cursor)}>{t(error === 'load' ? 'notify.retry' : 'notify.older')}</button>
              )}
              {unread > 0 && (
                <button className="btn btn--small" type="button" disabled={busy}
                  onClick={markAll}>{t('notify.markAll')}</button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
