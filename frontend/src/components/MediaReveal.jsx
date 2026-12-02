import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { useEffect, useState } from 'react'

/**
 * How a Playground picture or clip arrives (2026-12-03).
 *
 * While it renders, the stage "develops": a soft colour field that grows denser as the usual
 * render time runs out (an estimate: the providers report no progress), and says "almost ready"
 * near the end. When the result is in, it shows blurred and dim for a moment and then sharpens
 * into place. Only results finished in this page load play that; history opens as it is.
 * prefers-reduced-motion turns all of it into a plain cross-fade (styles.css).
 */
export function Developing({ sinceMs, expectedMs, shape = '', children }) {
  useLocaleRefresh()
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => { const id = setInterval(() => setNow(Date.now()), 500); return () => clearInterval(id) }, [])
  // Eases towards 0.95 and never claims to be done: a slow render stays "almost ready"
  const k = Math.max(0, now - sinceMs) / Math.max(1, expectedMs)
  const p = Math.min(0.95, 1 - Math.exp(-1.6 * k))
  const near = p >= 0.7
  return (
    <div className={`vs-stage vs-develop ${shape} ${near ? 'is-near' : ''}`} style={{ '--p': p.toFixed(3) }}>
      <span className="vs-develop__field" aria-hidden="true" />
      <div className="vs-rendering" role="status">
        {children}
        {near && <small className="vs-near">{tr('Deyarli tayyor…')}</small>}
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
