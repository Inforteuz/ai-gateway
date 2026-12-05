import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { IconExpand, IconX } from './icons.jsx'

/**
 * How a Playground picture or clip arrives (2026-12-03).
 *
 * While it renders, the stage "develops": a soft colour field that grows denser as the usual
 * render time runs out. The providers report no progress, so the figure is an estimate from the
 * model's own recent render times (2026-12-05: a percentage and the seconds left, as the user
 * asked for something to watch); past that time it says "almost ready" and never claims done.
 * When the result is in, it shows blurred and dim for a moment and then sharpens into place.
 * Only results finished in this page load play that; history opens as it is.
 * prefers-reduced-motion turns all of it into a plain cross-fade (styles.css).
 */
export function progressAt(elapsedMs, expectedMs) {
  const k = Math.max(0, elapsedMs) / Math.max(1, expectedMs)
  // Steady until the usual time is up, then creeps towards 99 %: a slow render stays "almost ready"
  return k < 1 ? 0.04 + 0.88 * k : Math.min(0.99, 0.92 + 0.07 * (1 - Math.exp(-2 * (k - 1))))
}

export function Developing({ sinceMs, expectedMs, shape = '', queued = false, children }) {
  useLocaleRefresh()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 500); return () => clearInterval(id) }, [])
  const elapsed = Math.max(0, now - sinceMs)
  const p = queued ? 0.02 : progressAt(elapsed, expectedMs)
  const left = Math.ceil((expectedMs - elapsed) / 1000)
  const near = !queued && p >= 0.7
  return (
    <div className={`vs-stage vs-develop ${shape} ${near ? 'is-near' : ''}`} style={{ '--p': p.toFixed(3) }}>
      <span className="vs-develop__field" aria-hidden="true" />
      <div className="vs-rendering" role="status">
        <span className="vs-progress" aria-hidden="true"><span style={{ width: `${(p * 100).toFixed(1)}%` }} /></span>
        {children}
        {!queued && (
          <span className="vs-eta" aria-live="off">
            <b>{Math.round(p * 100)}%</b>
            {left > 0
              ? <small>{tr('~{n} soniya qoldi', { n: left })}</small>
              : <small className="vs-near">{tr('Deyarli tayyor…')}</small>}
          </span>
        )}
      </div>
    </div>
  )
}

function useRevealed() {
  const [on, setOn] = useState(false)
  return [on, () => requestAnimationFrame(() => setOn(true))]
}

export function RevealImage({ src, alt, fresh }) {
  const [on, show] = useRevealed()
  return <img className={`is-image vs-reveal ${fresh ? 'is-fresh' : ''} ${on ? 'is-on' : ''}`} src={src} alt={alt} onLoad={show} onError={show} decoding="async" />
}

export function RevealVideo({ src, fresh, portrait }) {
  const [on, show] = useRevealed()
  // A fresh clip waits for its first frame, so the sharpening shows the picture, not black
  return (
    <video className={`vs-video vs-reveal ${portrait ? 'is-portrait' : ''} ${fresh ? 'is-fresh' : ''} ${on ? 'is-on' : ''}`}
           src={src} controls playsInline loop preload={fresh ? 'auto' : 'metadata'}
           onLoadedData={show} onLoadedMetadata={fresh ? undefined : show} onError={show} />
  )
}

/** The corner button on a finished card that opens it in the viewer. */
export function ExpandButton({ onClick }) {
  useLocaleRefresh()
  return (
    <button type="button" className="vs-expand" onClick={onClick} aria-label={tr('Kattaroq ko‘rish')} title={tr('Kattaroq ko‘rish')}>
      <IconExpand aria-hidden="true" />
    </button>
  )
}

/**
 * A finished picture or clip on its own, over the page (2026-12-05): opened from the card, from
 * the "ready" alert, and by itself when a clip finishes while the user watches the Playground.
 * Esc, the close button or a click outside closes it; focus goes back where it was.
 */
export function MediaViewer({ media, onClose }) {
  useLocaleRefresh()
  const closeRef = useRef(null)
  const open = Boolean(media)
  useEffect(() => {
    if (!open) return undefined
    const before = document.activeElement
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    closeRef.current?.focus()
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = overflow
      if (before && typeof before.focus === 'function') before.focus()
    }
  }, [open, onClose])
  if (!media) return null
  return createPortal(
    <div className="mv" role="dialog" aria-modal="true" aria-label={media.prompt || tr('Natija')} onClick={onClose}>
      <div className={`mv__frame ${media.portrait ? 'is-portrait' : ''}`} onClick={(e) => e.stopPropagation()}>
        {media.kind === 'video'
          ? <video className="mv__media" src={media.src} controls autoPlay playsInline loop />
          : <img className="mv__media" src={media.src} alt={media.prompt || ''} />}
        <div className="mv__bar">
          <p>{media.prompt}</p>
          <span className="mv__actions">
            {media.download && <a className="btn btn--small" href={media.src} download={media.download}>{tr('Yuklab olish')}</a>}
            <button ref={closeRef} type="button" className="mv__x" onClick={onClose} aria-label={tr('Yopish')}><IconX aria-hidden="true" /></button>
          </span>
        </div>
      </div>
    </div>,
    document.body,
  )
}
