import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useT } from '../i18n/index.jsx'
import { SITE_BUILD } from '../version.js'
import { IconRefresh, IconX } from './icons.jsx'
import '../site-version.css'

// A page left open keeps running the bundle it loaded. This asks the server which build it
// serves now (/version.json, never cached) every few minutes and whenever the tab comes back,
// and offers a reload when it differs. index.html is served with no-cache and the bundle file
// names carry a content hash, so the reload always fetches the new JS and CSS.
const POLL_MS = 5 * 60 * 1000
const MIN_GAP_MS = 30 * 1000
const DISMISS_KEY = 'sf-update-dismissed'
// The site and cabinet headers stick to the top: the banner sits just under them, never over them.
const HEADERS = '.site-top, .ctop'

function readDismissed() {
  try { return sessionStorage.getItem(DISMISS_KEY) } catch { return null }
}

export default function UpdateBanner() {
  const t = useT()
  const [next, setNext] = useState(null)
  const [dismissed, setDismissed] = useState(readDismissed)
  const [reloading, setReloading] = useState(false)
  const lastCheck = useRef(0)
  const [top, setTop] = useState(null)

  const check = useCallback(async (force = false) => {
    const now = Date.now()
    if (!force && now - lastCheck.current < MIN_GAP_MS) return
    lastCheck.current = now
    try {
      const r = await fetch('/version.json', { cache: 'no-store', headers: { Accept: 'application/json' } })
      if (!r.ok || !(r.headers.get('content-type') || '').includes('json')) return
      const data = await r.json()
      if (typeof data?.build === 'string' && data.build && data.build !== SITE_BUILD) setNext(data.build)
    } catch { /* offline or mid-deploy: the next check will tell */ }
  }, [])

  useEffect(() => {
    if (SITE_BUILD === 'dev') return undefined
    check(true)
    const id = setInterval(() => check(), POLL_MS)
    const onVisible = () => { if (document.visibilityState === 'visible') check() }
    const onFocus = () => check()
    // A lazy page chunk of the old build is gone after a deploy: find out right away.
    const onChunkError = () => check(true)
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onFocus)
    window.addEventListener('online', onFocus)
    window.addEventListener('vite:preloadError', onChunkError)
    return () => {
      clearInterval(id)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onFocus)
      window.removeEventListener('online', onFocus)
      window.removeEventListener('vite:preloadError', onChunkError)
    }
  }, [check])

  const visible = !!next && next !== dismissed
  useLayoutEffect(() => {
    if (!visible) return undefined
    const place = () => {
      const header = document.querySelector(HEADERS)
      const bottom = header ? header.getBoundingClientRect().bottom : 0
      setTop(bottom > 0 ? Math.round(bottom) + 8 : null)
    }
    place()
    // Moving between the site and the cabinet swaps the header without a resize or scroll.
    const id = setInterval(place, 1000)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, { passive: true })
    return () => {
      clearInterval(id)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place)
    }
  }, [visible])

  if (!visible) return null

  const dismiss = () => {
    try { sessionStorage.setItem(DISMISS_KEY, next) } catch { /* private window */ }
    setDismissed(next)
  }
  const reload = () => {
    setReloading(true)
    window.location.reload()
  }

  return (
    <div className="update-banner" role="status" aria-live="polite" style={top == null ? undefined : { top }}>
      <IconRefresh className="update-banner__ico" aria-hidden="true" />
      <span className="update-banner__text">{t('update.available')}</span>
      <button type="button" className="update-banner__go" onClick={reload} disabled={reloading}>
        {t('update.reload')}
      </button>
      <button type="button" className="update-banner__x" onClick={dismiss}
        aria-label={t('update.dismiss')} title={t('update.dismiss')}>
        <IconX width="16" height="16" />
      </button>
    </div>
  )
}
