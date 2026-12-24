// The site's motion, in one place. One idea holds it together: this product is a meter,
// so what is counted rolls (components/Rolling.jsx), a chart grows from its axis, and a
// selection slides to where it went. Movement answers something: a click, a new number, a
// chart coming into view. Durations and curves are tokens in styles.css; the keyframes are in
// motion.css. Everything here does nothing when the visitor asked for reduced motion.
import { useCallback } from 'react'

const OUT = 'cubic-bezier(0.2, 0.8, 0.2, 1)'

export function reducedMotion() {
  try { return window.matchMedia('(prefers-reduced-motion: reduce)').matches } catch { return true }
}

// ---------- selection that slides ----------
// Every tab strip and segmented control marks its choice with `is-on` (the sidebar with
// `is-active`) and draws the highlight as `::before`. When the mark moves from one item to
// another in the same strip, the highlight starts where the old one was. One observer covers
// all of them, so a new strip needs only the class names, no code.
const STRIPS = '.seg, .lang-switch, .cat-tabs, .code-tabs, .status-tabs, .pg-modes, .side-nav'
const MARKED = /(^|\s)(is-on|is-active)(\s|$)/

/** Where the highlight must start inside `to` to sit exactly over `from`. */
export function slideFrom(a, b) {
  return {
    left: `${a.left - b.left}px`, right: `${b.right - a.right}px`,
    top: `${a.top - b.top}px`, bottom: `${b.bottom - a.bottom}px`,
  }
}

function slide(from, to, strip) {
  const a = from.getBoundingClientRect(), b = to.getBoundingClientRect()
  if (!a.width || !b.width) return
  const timing = { duration: 280, easing: OUT }
  if (strip.matches('.side-nav')) {
    // the pill and the bar beside it travel together, up or down only
    const frames = [{ transform: `translateY(${a.top - b.top}px)` }, { transform: 'none' }]
    to.animate(frames, { ...timing, pseudoElement: '::before' })
    to.animate(frames, { ...timing, pseudoElement: '::after' })
    return
  }
  const start = slideFrom(a, b)
  // the underline of .status-tabs is 2 px high: only its ends move
  if (strip.matches('.status-tabs')) { delete start.top; delete start.bottom }
  const end = Object.fromEntries(Object.keys(start).map((k) => [k, '0px']))
  to.animate([start, end], { ...timing, pseudoElement: '::before' })
}

export function installSlidingSelection() {
  if (typeof MutationObserver === 'undefined' || !Element.prototype.animate) return () => {}
  const observer = new MutationObserver((records) => {
    const moves = new Map()
    for (const r of records) {
      const strip = r.target.closest(STRIPS)
      if (!strip) continue
      const was = MARKED.test(r.oldValue || ''), is = MARKED.test(r.target.getAttribute('class') || '')
      if (was === is) continue
      const move = moves.get(strip) || {}
      move[is ? 'to' : 'from'] = r.target
      moves.set(strip, move)
    }
    if (!moves.size || reducedMotion()) return
    for (const [strip, { from, to }] of moves) if (from && to) slide(from, to, strip)
  })
  observer.observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'], attributeOldValue: true })
  return () => observer.disconnect()
}

// ---------- theme: the new colours spread from the button that was pressed ----------
export function revealFrom(event, change) {
  const box = event?.currentTarget?.getBoundingClientRect?.()
  if (!box?.width || !document.startViewTransition || reducedMotion()) { change(); return }
  const x = box.left + box.width / 2, y = box.top + box.height / 2
  const far = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y))
  document.startViewTransition(change).ready.then(() => {
    document.documentElement.animate(
      { clipPath: [`circle(0px at ${x}px ${y}px)`, `circle(${far}px at ${x}px ${y}px)`] },
      { duration: 460, easing: 'cubic-bezier(0.4, 0, 0.2, 1)', pseudoElement: '::view-transition-new(root)' },
    )
  }).catch(() => { /* skipped by the browser: the theme has changed anyway */ })
}

// ---------- closing ----------
/** React removes a closed dialog at once. A copy of it stays for a moment to fade out, so a
 *  dialog leaves the way it came. The copy is inert and is not `.overlay`, so Escape and focus
 *  never reach it. `host` keeps it under the same tokens (the cabinet redefines them). */
export function fadeOutCopy(node, host) {
  if (reducedMotion() || !host?.isConnected) return
  const copy = node.cloneNode(true)
  copy.classList.replace('overlay', 'overlay-leaving')
  copy.inert = true
  copy.setAttribute('aria-hidden', 'true')
  for (const el of copy.querySelectorAll('[id], [role]')) { el.removeAttribute('id'); el.removeAttribute('role') }
  host.append(copy)
  setTimeout(() => copy.remove(), 170)
}

// ---------- charts wait until they are seen ----------
/** Ref callback: holds the entrance animations inside the element (motion.css, `[data-wait]`)
 *  until it scrolls into view. Without IntersectionObserver nothing is held. */
export function useSeen() {
  return useCallback((el) => {
    if (!el || typeof IntersectionObserver === 'undefined' || reducedMotion()) return undefined
    el.setAttribute('data-wait', '')
    const seen = () => { el.removeAttribute('data-wait'); observer.disconnect() }
    const observer = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) seen() }, { threshold: 0.15 })
    observer.observe(el)
    return seen
  }, [])
}
