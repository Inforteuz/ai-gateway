// Tells the user a Playground picture or clip is ready (or failed) wherever they are in the
// console (2026-12-05): a card in the corner with a button that opens it, a badge on the
// Playground link until they look, and a system notification while the tab is in the background
// (when the browser allows it). Not while they are watching that tab of the Playground: the card
// there reveals the result itself. The polling lives in mediaActivity.js.
import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { markUnseen, onFinished, startActivity } from '../mediaActivity.js'
import { IconImage, IconVideo, IconX } from './icons.jsx'
import { NotifyPermission } from './SupportAlerts.jsx'
import './support.css'

const SHOW_MS = 15_000
const granted = () => typeof window !== 'undefined' && 'Notification' in window && window.Notification.permission === 'granted'

function titleOf(item) {
  if (item.kind === 'video') return item.status === 'completed' ? tr('Videongiz tayyor') : tr('Video yaratilmadi. Pul yechilmadi.')
  return item.status === 'completed' ? tr('Rasmingiz tayyor') : tr('Rasm chizilmadi. Pul yechilmadi.')
}

function linkOf(item) {
  const open = item.status === 'completed' ? `&open=${item.kind === 'image' ? item.media_id : item.id}` : ''
  return `/app/playground?mode=${item.kind}${open}`
}

export default function MediaAlerts() {
  useLocaleRefresh()
  const nav = useNavigate()
  const location = useLocation()
  const [card, setCard] = useState(null)
  const where = useRef(location)
  where.current = location

  useEffect(() => { startActivity() }, [])
  useEffect(() => onFinished((items) => {
    const loc = where.current
    const mode = new URLSearchParams(loc.search).get('mode') || 'text'
    const watching = (kind) => !document.hidden && loc.pathname === '/app/playground' && mode === kind
    const news = items.filter((i) => !watching(i.kind))
    if (!news.length) return
    markUnseen(news)
    const last = news[0]
    const title = titleOf(last)
    if (document.hidden && granted()) {
      try {
        const note = new window.Notification(title, { body: last.prompt || '', tag: `sf-media-${last.id}` })
        note.onclick = () => { window.focus(); nav(linkOf(last)); note.close() }
      } catch { /* some mobile browsers allow notifications only from a service worker */ }
    }
    setCard({ id: last.id, title, body: last.prompt, link: linkOf(last), kind: last.kind,
      ok: last.status === 'completed', more: news.length - 1 })
  }), [nav])

  // the card leaves by itself, and as soon as the user opens the Playground tab it points at
  useEffect(() => {
    if (!card) return undefined
    const id = setTimeout(() => setCard(null), SHOW_MS)
    return () => clearTimeout(id)
  }, [card])
  useEffect(() => {
    if (card && location.pathname === '/app/playground' && new URLSearchParams(location.search).get('mode') === card.kind) setCard(null)
  }, [location, card])

  if (!card) return null
  const Icon = card.kind === 'video' ? IconVideo : IconImage
  return (
    <div className={`sc-alert ma-alert ${card.ok ? '' : 'is-failed'}`} role="status" aria-live="polite">
      <span className="sc-alert__ico"><Icon /></span>
      <div className="sc-alert__main">
        <b>{card.title}</b>
        {card.body && <p>{card.body}</p>}
        {card.more > 0 && <small className="ma-alert__more">{tr('Yana {n} ta natija', { n: card.more })}</small>}
        <div className="ma-alert__actions">
          <button type="button" className="btn btn--small btn--primary" onClick={() => { setCard(null); nav(card.link) }}>
            {card.ok ? tr('Ko‘rish') : tr('Playgroundni ochish')}
          </button>
          <NotifyPermission />
        </div>
      </div>
      <button type="button" className="sc-alert__x" aria-label={tr('Yopish')} onClick={() => setCard(null)}>
        <IconX />
      </button>
    </div>
  )
}
