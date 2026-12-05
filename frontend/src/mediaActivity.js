// Playground pictures and clips the account is rendering, and the moment each one finishes
// (2026-12-05). One poller for the whole console (GET /portal/playground/activity):
//  - the studios read the usual render time of a running job from it (a countdown on the card);
//  - MediaAlerts shows a card in the corner and a system notification when something finishes,
//    wherever the user is, and the Playground link carries a badge until it is opened.
// It polls fast only while something renders; otherwise once a minute (a job started on another
// device still gets noticed). kickActivity() makes it look now, right after a job is queued.
import { useEffect, useState } from 'react'
import { api } from './api.js'

const FAST_MS = 4000
const HIDDEN_MS = 20_000
const IDLE_MS = 60_000
const SEEN_KEY = 'sf-media-seen'        // when this browser last read the activity (any tab)
const ALERTED_KEY = 'sf-media-alerted'  // finished jobs already announced, so two tabs do not both
const UNSEEN_KEY = 'sf-media-unseen'    // finished jobs not looked at yet: the Playground badge

const ACTIVE = new Set(['queued', 'running'])
const state = { items: [], unseen: readList(UNSEEN_KEY) }
const listeners = new Set()
const finishListeners = new Set()
let timer = null
let started = false
let polling = false
let known = new Map()                    // id -> last status seen in this page load

function readList(key) {
  try { return JSON.parse(localStorage.getItem(key) || '[]') } catch { return [] }
}
function writeList(key, list) {
  try { localStorage.setItem(key, JSON.stringify(list.slice(-60))) } catch { /* private window */ }
}
function readSeen() {
  try { return Number(localStorage.getItem(SEEN_KEY)) || 0 } catch { return 0 }
}

function emit() { listeners.forEach((fn) => fn({ ...state })) }

export const isActive = (item) => ACTIVE.has(item?.status)

async function poll() {
  if (polling) return
  polling = true
  let r
  try {
    const since = Math.max(readSeen(), Math.round(Date.now() / 1000) - 3600)
    r = await api.get(`/portal/playground/activity?since=${since}`)
  } catch {
    polling = false
    schedule()
    return
  }
  polling = false
  try { localStorage.setItem(SEEN_KEY, String(r.now)) } catch { /* private window */ }
  const alerted = new Set(readList(ALERTED_KEY))
  const fresh = []
  for (const item of r.items || []) {
    const before = known.get(item.id)
    known.set(item.id, item.status)
    if (isActive(item) || alerted.has(item.id)) continue
    // finished: announced once, when it was seen running here or finished since the last read
    if (before === undefined || ACTIVE.has(before)) fresh.push(item)
  }
  // a finished job the server no longer returns stays as it was last seen
  const byId = new Map(state.items.map((i) => [i.id, i]))
  for (const item of r.items || []) byId.set(item.id, item)
  state.items = [...byId.values()].sort((a, b) => b.created_at - a.created_at).slice(0, 40)
  if (fresh.length) {
    writeList(ALERTED_KEY, [...alerted, ...fresh.map((i) => i.id)])
    finishListeners.forEach((fn) => fn(fresh))
  }
  emit()
  schedule()
}

function schedule() {
  clearTimeout(timer)
  const busy = state.items.some(isActive)
  const delay = document.hidden ? (busy ? HIDDEN_MS : IDLE_MS) : busy ? FAST_MS : IDLE_MS
  timer = setTimeout(poll, delay)
}

/** Starts the poller (once per page load); the console shell calls it for a signed-in user. */
export function startActivity() {
  if (started) return
  started = true
  known = new Map()
  document.addEventListener('visibilitychange', () => { if (!document.hidden) poll() })
  poll()
}

/** A job was just queued: look now, and keep looking fast while it renders. */
export function kickActivity() {
  if (!started) return
  setTimeout(poll, 600)
}

/** Finished jobs not looked at yet count on the Playground link. */
export function markUnseen(items) {
  state.unseen = [...new Set([...state.unseen, ...items.map((i) => `${i.kind}:${i.id}`)])]
  writeList(UNSEEN_KEY, state.unseen)
  emit()
}
export function clearUnseen(kind = null) {
  const keep = kind ? state.unseen.filter((key) => !key.startsWith(`${kind}:`)) : []
  if (keep.length === state.unseen.length) return
  state.unseen = keep
  writeList(UNSEEN_KEY, keep)
  emit()
}

export function onFinished(fn) {
  finishListeners.add(fn)
  return () => finishListeners.delete(fn)
}

export function useMediaActivity() {
  const [snap, setSnap] = useState(() => ({ ...state }))
  useEffect(() => {
    listeners.add(setSnap)
    setSnap({ ...state })
    return () => { listeners.delete(setSnap) }
  }, [])
  return snap
}

/** The activity row of one job, if the poller knows it. */
export function activityOf(snap, id) {
  return snap.items.find((i) => i.id === id || i.media_id === id) || null
}
