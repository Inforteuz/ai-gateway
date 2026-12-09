// The site follows the season in Tashkent: snow in winter, apricot blossom in spring,
// warm light in summer, plane-tree leaves in autumn. The season is written to
// <html data-season="..."> (tokens in styles.css); the falling layer is
// components/SeasonSky.jsx and can be turned off with components/SeasonToggle.jsx.
// No React here, so tests/season.test.mjs can import it under plain Node.

export const SEASONS = ['winter', 'spring', 'summer', 'autumn']

// Meteorological seasons: December–February is winter, and so on.
const BY_MONTH = ['winter', 'winter', 'spring', 'spring', 'spring', 'summer',
  'summer', 'summer', 'autumn', 'autumn', 'autumn', 'winter']

/** month: 1–12 */
export function seasonOfMonth(month) {
  return BY_MONTH[(((Number(month) - 1) % 12) + 12) % 12]
}

/** The season on this date in Tashkent, whatever the visitor's own time zone. */
export function seasonAt(date = new Date()) {
  const month = new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Tashkent', month: 'numeric' }).format(date)
  return seasonOfMonth(month)
}

/** `?season=spring` previews another season (not stored). */
export function seasonOverride(search) {
  const asked = new URLSearchParams(search || '').get('season')
  return SEASONS.includes(asked) ? asked : null
}

export function currentSeason() {
  if (typeof location !== 'undefined') {
    const asked = seasonOverride(location.search)
    if (asked) return asked
  }
  return seasonAt()
}

export function initSeason() {
  document.documentElement.setAttribute('data-season', currentSeason())
}

// ---------- falling layer on/off ----------
// Stored as 'on' / 'off'. With nothing stored it is on, unless the visitor asked the
// system for reduced motion.
const FX_KEY = 'sf-season-fx'

export function fxDefault(stored, reducedMotion) {
  if (stored === 'on') return true
  if (stored === 'off') return false
  return !reducedMotion
}

let fx = null
const listeners = new Set()

function prefersReducedMotion() {
  try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches } catch { return false }
}

export function fxEnabled() {
  if (fx === null) {
    let stored = null
    try { stored = localStorage.getItem(FX_KEY) } catch { /* private window */ }
    fx = fxDefault(stored, prefersReducedMotion())
  }
  return fx
}

export function setFxEnabled(on) {
  fx = !!on
  try { localStorage.setItem(FX_KEY, fx ? 'on' : 'off') } catch { /* private window */ }
  listeners.forEach((f) => f())
}

export function subscribeFx(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}
