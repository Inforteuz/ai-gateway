// Tells the reader about new support messages anywhere in the console: the sidebar badge
// count, an "(n)" prefix in the tab title, a small card in the corner with the message, and,
// when the browser allows it, a system notification while the tab is in the background.
// The user hears about administrator replies; an administrator about user messages.
//
// It polls the cheap `.../support/unread` endpoint. In a hidden tab it polls less often and
// only when system notifications are allowed (nobody would see anything else).
import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { useT } from '../i18n/index.jsx'
import { IconBell, IconHeadset, IconX } from './icons.jsx'
import { onUnread, shouldAlert, titled } from './supportChat.js'
import './support.css'

const VISIBLE_MS = 20_000
const HIDDEN_MS = 60_000
const SHOW_MS = 12_000

const canNotify = () => typeof window !== 'undefined' && 'Notification' in window
const granted = () => canNotify() && window.Notification.permission === 'granted'

function readAlerted(key) {
  try { return Number(localStorage.getItem(key)) || 0 } catch { return 0 }
}
function writeAlerted(key, id) {
  try { localStorage.setItem(key, String(id)) } catch { /* private window */ }
}

/** A button that asks the browser for notification permission; hidden once decided. */
export function NotifyPermission() {
  const t = useT()
  const [state, setState] = useState(() => (canNotify() ? window.Notification.permission : 'unsupported'))
  if (state !== 'default') return null
  const ask = async () => {
    try { setState(await window.Notification.requestPermission()) } catch { setState('denied') }
  }
  return (
    <button type="button" className="btn btn--small btn--ghost sc-notify" onClick={ask} title={t('support.alert.enableHint')}>
      <IconBell /> <span>{t('support.alert.enable')}</span>
    </button>
  )
}

export default function SupportAlerts({ isAdmin, onCount }) {
  const t = useT()
  const nav = useNavigate()
  const location = useLocation()
  const [card, setCard] = useState(null)
  const [count, setCount] = useState(0)
  const where = useRef(location)
  where.current = location
  const onCountRef = useRef(onCount)
  onCountRef.current = onCount
  const tRef = useRef(t)
  tRef.current = t

  const key = `sf-support-alerted-${isAdmin ? 'admin' : 'user'}`
  const linkOf = (last) => (isAdmin ? `/app/admin/support?u=${last.user_id}` : '/app/support')

  useEffect(() => {
    let alive = true
    let lastPoll = 0
    const path = isAdmin ? '/portal/admin/support/unread' : '/portal/account/support/unread'
    const update = (n) => { setCount(n); onCountRef.current?.(n) }

    const poll = async (force = false) => {
      const now = Date.now()
      if (document.hidden && (!granted() || now - lastPoll < HIDDEN_MS - 1000)) return
      if (!force && !document.hidden && now - lastPoll < VISIBLE_MS - 1000) return
      lastPoll = now
      let r
      try { r = await api.get(path) } catch { return }
      if (!alive) return
      update(r.unread)
      const loc = where.current
      if (!shouldAlert(r.last, readAlerted(key), { pathname: loc.pathname, search: loc.search, admin: isAdmin })) return
      writeAlerted(key, r.last.id)
      const title = isAdmin ? tRef.current('support.alert.admin', { name: r.last.name }) : tRef.current('support.alert.user')
      if (document.hidden && granted()) {
        try {
          const note = new window.Notification(title, { body: r.last.body, tag: `sf-support-${isAdmin ? 'a' : 'u'}` })
          const link = linkOf(r.last)
          note.onclick = () => { window.focus(); nav(link); note.close() }
        } catch { /* some mobile browsers allow notifications only from a service worker */ }
      }
      setCard({ title, body: r.last.body, link: linkOf(r.last), id: r.last.id })
    }

    poll(true)
    const id = setInterval(() => poll(), 5000)
    const onVisible = () => { if (!document.hidden) poll(true) }
    document.addEventListener('visibilitychange', onVisible)
    const off = onUnread((n) => update(n))
    return () => { alive = false; clearInterval(id); off(); document.removeEventListener('visibilitychange', onVisible) }
    // linkOf only reads isAdmin, which is a dependency
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAdmin, key, nav])

  // the tab title carries the count
  useEffect(() => {
    document.title = titled(document.title, count)
  }, [count])
  useEffect(() => () => { document.title = titled(document.title, 0) }, [])

  // the card leaves by itself, and as soon as the reader opens that conversation
  useEffect(() => {
    if (!card) return undefined
    const id = setTimeout(() => setCard(null), SHOW_MS)
    return () => clearTimeout(id)
  }, [card])
  useEffect(() => {
    if (card && location.pathname + location.search === card.link) setCard(null)
  }, [location, card])

  if (!card) return null
  return (
    <div className="sc-alert" role="status" aria-live="polite">
      <span className="sc-alert__ico"><IconHeadset /></span>
      <div className="sc-alert__main">
        <b>{card.title}</b>
        <p>{card.body}</p>
        <button type="button" className="btn btn--small btn--primary" onClick={() => { setCard(null); nav(card.link) }}>
          {t('support.alert.open')}
        </button>
      </div>
      <button type="button" className="sc-alert__x" aria-label={t('support.alert.close')} onClick={() => setCard(null)}>
        <IconX />
      </button>
    </div>
  )
}
