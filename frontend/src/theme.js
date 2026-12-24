// Color theme: auto (system), light or dark.
// Persisted in localStorage and applied as <html data-theme="...">.
// One value for the whole page: the sidebar, the public top bar and the quick search all
// change it and all show it.
import { useSyncExternalStore } from 'react'
import { flushSync } from 'react-dom'
import { revealFrom } from './motion.js'

const KEY = 'sf-theme'
const VALUES = ['auto', 'light', 'dark']

function apply(mode) {
  const html = document.documentElement
  if (mode === 'auto') html.removeAttribute('data-theme')
  else html.setAttribute('data-theme', mode)
}

function readStored() {
  try {
    const stored = localStorage.getItem(KEY)
    return VALUES.includes(stored) ? stored : 'auto'
  } catch {
    return 'auto' // private mode or blocked storage
  }
}

let mode = null
const listeners = new Set()
const getMode = () => (mode ??= readStored())
const subscribe = (listener) => { listeners.add(listener); return () => listeners.delete(listener) }

function isDark(m) {
  if (m !== 'auto') return m === 'dark'
  try { return window.matchMedia('(prefers-color-scheme: dark)').matches } catch { return false }
}

export function initTheme() {
  apply(getMode())
}

/** `event`: the click that asked for it; the new colours spread from that button. */
export function setTheme(next, event) {
  if (!VALUES.includes(next) || next === getMode()) return
  const visible = isDark(next) !== isDark(getMode())
  const change = () => {
    mode = next
    apply(next)
    try { localStorage.setItem(KEY, next) } catch { /* private window */ }
    flushSync(() => listeners.forEach((l) => l()))
  }
  if (visible) revealFrom(event, change)
  else change()
}

export function useTheme() {
  const current = useSyncExternalStore(subscribe, getMode, () => 'auto')
  // Cycles through the modes: auto → light → dark → auto
  const cycle = (event) => setTheme(VALUES[(VALUES.indexOf(current) + 1) % VALUES.length], event)
  return { mode: current, setMode: setTheme, cycle }
}
