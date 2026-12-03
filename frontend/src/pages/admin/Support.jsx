// Admin: the support inbox. Conversations on the left (newest first, unread counts), the
// open conversation on the right with who the user is. On a phone only one side shows:
// the list at /app/admin/support, the conversation at /app/admin/support?u=<user id>.
// (A query, not a path segment: the console remounts a page when its path changes.)
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, qs } from '../../api.js'
import UserAvatar from '../../components/Avatar.jsx'
import { NotifyPermission } from '../../components/SupportAlerts.jsx'
import SupportChat from '../../components/SupportChat.jsx'
import { IconArrowLeft, IconChat } from '../../components/icons.jsx'
import { PageHead } from '../../components/ui.jsx'
import { announceUnread, dayKey } from '../../components/supportChat.js'
import { fmtClock, fmtDateTime, fmtDay, fmtSom } from '../../format.js'
import { useLang, useT } from '../../i18n/index.jsx'
import '../../components/support.css'

const POLL_MS = 5000

function when(ts) {
  return dayKey(ts) === dayKey(Math.floor(Date.now() / 1000)) ? fmtClock(ts) : fmtDay(dayKey(ts))
}

function Inbox({ items, active, query, setQuery, error }) {
  const t = useT()
  return (
    <div className="sadmin-list">
      <div className="sadmin-search">
        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} maxLength={100}
          placeholder={t('support.admin.search')} aria-label={t('support.admin.search')} />
      </div>
      <div className="sadmin-items">
        {items === null && !error && <div className="sadmin-none">{t('support.loading')}</div>}
        {error && items === null && <div className="sadmin-none">{t('support.loadError')}</div>}
        {items && items.length === 0 && (
          <div className="sadmin-none">{query.trim() ? t('support.admin.notFound') : t('support.admin.empty')}</div>
        )}
        {items && items.map((it) => (
          <Link key={it.user.id} to={`/app/admin/support?u=${it.user.id}`}
            className={`sadmin-item ${active === it.user.id ? 'is-active' : ''} ${it.unread ? 'is-unread' : ''}`}
            aria-current={active === it.user.id ? 'page' : undefined}>
            <UserAvatar user={it.user} />
            <span className="sadmin-item__name">{it.user.name || it.user.email}</span>
            <span className="sadmin-item__time">{when(it.last_at)}</span>
            <span className="sadmin-item__text">
              {it.last_from === 'admin' && <i>{t('support.admin.you')} </i>}{it.last_text}
            </span>
            {it.unread > 0
              ? <span className="sadmin-unread" aria-label={t('support.unreadN', { n: it.unread })}>{it.unread}</span>
              : <span />}
          </Link>
        ))}
      </div>
    </div>
  )
}

function ChatHead({ user }) {
  const t = useT()
  useLang()
  return (
    <header className="sc-head">
      <Link to="/app/admin/support" className="sadmin-back" aria-label={t('support.admin.back')} title={t('support.admin.back')}>
        <IconArrowLeft />
      </Link>
      {user ? <UserAvatar user={user} className="avatar sc-head__ava" /> : <span className="sc-head__ava" />}
      <span className="sc-head__who">
        <b>{user ? (user.name || user.email) : '…'}</b>
        {user && (
          <span className="sadmin-facts">
            <span>{user.email}</span>
            <span>{t('support.admin.balance')}: <b>{fmtSom(user.balance)}</b></span>
            <span>{t('support.admin.joined')}: {fmtDateTime(user.created_at)}</span>
            {user.role === 'admin' && <span>{t('support.admin.admin')}</span>}
            {user.status !== 'active' && <span>{t(`support.admin.status.${user.status}`)}</span>}
          </span>
        )}
      </span>
    </header>
  )
}

export default function AdminSupport() {
  const t = useT()
  const [params] = useSearchParams()
  const active = Number(params.get('u')) || null
  const [items, setItems] = useState(null)
  const [error, setError] = useState(false)
  const [query, setQuery] = useState('')
  const [user, setUser] = useState(null)
  const queryRef = useRef(query)
  queryRef.current = query

  const reload = useCallback(() => {
    const q = queryRef.current.trim()
    return api.get(`/portal/admin/support${qs({ q })}`).then((r) => {
      if (queryRef.current.trim() !== q) return
      setItems(r.items); setError(false); announceUnread(r.unread)
    }).catch(() => setError(true))
  }, [])

  // the list: at once, after typing settles, and every few seconds while visible
  useEffect(() => {
    const id = setTimeout(reload, query ? 250 : 0)
    return () => clearTimeout(id)
  }, [query, reload])
  useEffect(() => {
    const id = setInterval(() => { if (!document.hidden) reload() }, POLL_MS)
    return () => clearInterval(id)
  }, [reload])

  useEffect(() => { setUser(null) }, [active])

  const onData = useCallback((r) => {
    if (r.user) setUser(r.user)
    announceUnread(r.unread)
    // the opened conversation is read now: drop its badge without waiting for the list poll
    setItems((cur) => cur && cur.map((it) => (it.user.id === r.user?.id && it.unread ? { ...it, unread: 0 } : it)))
  }, [])

  return (
    <div className="support-admin">
      <PageHead title={t('support.adminNav')} lead={t('support.admin.lead')} action={<NotifyPermission />} />
      <div className={`sadmin ${active ? 'has-chat' : ''}`}>
        <Inbox items={items} active={active} query={query} setQuery={setQuery} error={error} />
        <div className="sadmin-chat sc-panel">
          {active ? (
            <>
              <ChatHead user={user} />
              <SupportChat key={active} path={`/portal/admin/support/${active}`} side="admin" onData={onData}
                placeholder={t('support.admin.placeholder')}
                empty={<div className="sc-hello"><p>{t('support.admin.emptyChat')}</p></div>} />
            </>
          ) : (
            <div className="sadmin-pick">
              <span className="sc-hello__ico"><IconChat /></span>
              <b>{t('support.admin.pick')}</b>
              <p>{t('support.admin.pickHint')}</p>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
