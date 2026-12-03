// One support conversation, drawn like a messenger: bubbles by day, own messages on the right
// with read ticks, a composer that grows with the text. The same component serves the user
// (side "user") and the administrator (side "admin"); only the paths differ.
//
// New messages arrive by polling `path?after=<last id>` every POLL_MS while the tab is
// visible. The GET also marks the other side's messages read on the server.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { fmtClock, fmtDay } from '../format.js'
import { useT } from '../i18n/index.jsx'
import { IconCheck, IconSend } from './icons.jsx'
import { MESSAGE_MAX, dayKey, groupByDay, lastId, mergeMessages } from './supportChat.js'
import './support.css'

const POLL_MS = 4000

function DayChip({ day }) {
  const t = useT()
  const now = Math.floor(Date.now() / 1000)
  let label = fmtDay(day)
  if (day === dayKey(now)) label = t('support.today')
  else if (day === dayKey(now - 86400)) label = t('support.yesterday')
  return <div className="sc-day"><span>{label}</span></div>
}

function Ticks({ seen }) {
  const t = useT()
  return (
    <span className={`sc-ticks ${seen ? 'is-seen' : ''}`} title={seen ? t('support.seen') : t('support.sent')}>
      <IconCheck />{seen && <IconCheck />}
    </span>
  )
}

/**
 * path     GET/POST endpoint of the conversation
 * side     'user' | 'admin': whose messages are "mine"
 * onData   called with every GET response (user card, unread counts)
 * empty    what the empty conversation shows
 */
export default function SupportChat({ path, side, onData, empty, placeholder, autoFocus = true }) {
  const t = useT()
  const [messages, setMessages] = useState([])
  const [seenUpto, setSeenUpto] = useState(0)
  const [hasMore, setHasMore] = useState(false)
  const [state, setState] = useState('loading') // loading | ready | error
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  const [olderBusy, setOlderBusy] = useState(false)
  const listRef = useRef(null)
  const inputRef = useRef(null)
  const stick = useRef(true)     // keep the view at the bottom while the reader is there
  const keepOffset = useRef(null) // after loading older messages: distance from the bottom
  const msgsRef = useRef(messages)
  msgsRef.current = messages
  const onDataRef = useRef(onData)
  onDataRef.current = onData

  const apply = useCallback((r) => {
    if (typeof r.seen_upto === 'number') setSeenUpto(r.seen_upto)
    onDataRef.current?.(r)
  }, [])

  // first page (and again when the conversation changes)
  useEffect(() => {
    let alive = true
    setMessages([]); setHasMore(false); setState('loading'); setProblem(''); setText(''); stick.current = true
    api.get(path).then((r) => {
      if (!alive) return
      setMessages(r.messages); setHasMore(r.has_more); setState('ready'); apply(r)
    }).catch(() => { if (alive) setState('error') })
    return () => { alive = false }
  }, [path, apply])

  // polling for new messages
  useEffect(() => {
    if (state !== 'ready') return undefined
    let alive = true
    let running = false
    const poll = async () => {
      if (running || document.hidden) return
      running = true
      try {
        const r = await api.get(`${path}?after=${lastId(msgsRef.current)}`)
        if (!alive) return
        if (r.messages.length) setMessages((cur) => mergeMessages(cur, r.messages))
        apply(r)
      } catch { /* the next poll tries again */ } finally { running = false }
    }
    const id = setInterval(poll, POLL_MS)
    const onVisible = () => { if (!document.hidden) poll() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { alive = false; clearInterval(id); document.removeEventListener('visibilitychange', onVisible) }
  }, [state, path, apply])

  // scrolling: stay at the bottom for new messages, keep the place when older ones load above
  useLayoutEffect(() => {
    const el = listRef.current
    if (!el) return
    if (keepOffset.current != null) {
      el.scrollTop = el.scrollHeight - keepOffset.current
      keepOffset.current = null
    } else if (stick.current) {
      el.scrollTop = el.scrollHeight
    }
  }, [messages, state])

  useEffect(() => { if (state === 'ready' && autoFocus) inputRef.current?.focus({ preventScroll: true }) }, [state, autoFocus])

  // the composer grows with the text up to a few lines
  useLayoutEffect(() => {
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`
  }, [text])

  const onScroll = () => {
    const el = listRef.current
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80
  }

  const loadOlder = async () => {
    const first = messages[0]
    if (!first || olderBusy) return
    setOlderBusy(true)
    try {
      const r = await api.get(`${path}?before=${first.id}`)
      const el = listRef.current
      keepOffset.current = el ? el.scrollHeight - el.scrollTop : null
      setMessages((cur) => mergeMessages(cur, r.messages))
      setHasMore(r.has_more)
    } catch { /* the button stays */ } finally { setOlderBusy(false) }
  }

  const send = async (e) => {
    e?.preventDefault()
    const body = text.trim()
    if (!body || busy) return
    if (body.length > MESSAGE_MAX) { setProblem(t('support.tooLong', { n: MESSAGE_MAX })); return }
    // the box empties at once, so text typed while this one is on its way is kept;
    // on failure the message comes back unless something new was typed meanwhile
    setBusy(true); setProblem(''); setText('')
    try {
      const r = await api.post(path, { body })
      stick.current = true
      setMessages((cur) => mergeMessages(cur, [r.message]))
    } catch (err) {
      setText((cur) => cur || body)
      setProblem(err.status === 429 ? t('support.slowDown') : err.message)
    } finally {
      setBusy(false)
      inputRef.current?.focus({ preventScroll: true })
    }
  }

  const onKey = (e) => {
    // Enter sends, Shift+Enter breaks the line; not while an input method is composing
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send() }
  }

  const left = MESSAGE_MAX - text.length
  return (
    <div className="sc">
      <div className="sc-list" ref={listRef} onScroll={onScroll} aria-live="polite">
        {state === 'loading' && <div className="sc-note">{t('support.loading')}</div>}
        {state === 'error' && <div className="sc-note sc-note--bad">{t('support.loadError')}</div>}
        {state === 'ready' && hasMore && (
          <div className="sc-more">
            <button type="button" className="btn btn--small btn--ghost" onClick={loadOlder} disabled={olderBusy}>
              {t('support.older')}
            </button>
          </div>
        )}
        {state === 'ready' && messages.length === 0 && <div className="sc-empty">{empty}</div>}
        {groupByDay(messages).map((g) => (
          <section key={g.day} className="sc-group">
            <DayChip day={g.day} />
            {g.items.map((m, i) => {
              const mine = m.from === side
              const next = g.items[i + 1]
              const tail = !next || next.from !== m.from
              return (
                <div key={m.id} className={`sc-row ${mine ? 'is-mine' : 'is-theirs'} ${tail ? 'has-tail' : ''}`}>
                  <div className="sc-bubble">
                    <span className="sc-text">{m.body}</span>
                    <span className="sc-meta">
                      <time dateTime={new Date(m.created_at * 1000).toISOString()}>{fmtClock(m.created_at)}</time>
                      {mine && <Ticks seen={m.id <= seenUpto} />}
                    </span>
                  </div>
                </div>
              )
            })}
          </section>
        ))}
      </div>

      <form className="sc-compose" onSubmit={send}>
        <label className="sr-only" htmlFor={`sc-input-${side}`}>{t('support.message')}</label>
        <textarea id={`sc-input-${side}`} ref={inputRef} rows={1} value={text} maxLength={MESSAGE_MAX + 200}
          placeholder={placeholder || t('support.placeholder')} disabled={state !== 'ready'}
          onChange={(e) => { setText(e.target.value); if (problem) setProblem('') }} onKeyDown={onKey} />
        <button type="submit" className="sc-send" disabled={busy || !text.trim() || state !== 'ready'}
          aria-label={t('support.send')} title={t('support.send')}>
          <IconSend />
        </button>
      </form>
      {(problem || left < 200) && (
        <div className="sc-foot">
          {problem && <span className="sc-problem" role="alert">{problem}</span>}
          {left < 200 && <span className={`sc-count ${left < 0 ? 'is-over' : ''}`}>{left}</span>}
        </div>
      )}
    </div>
  )
}
