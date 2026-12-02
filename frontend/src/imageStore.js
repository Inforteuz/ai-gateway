import { useEffect, useState } from 'react'
import { api, ApiError } from './api.js'

/**
 * Playground image results that outlive the page.
 *
 * The request runs here, not in the component: leaving the Playground while a picture is being
 * drawn no longer throws the result away (the user was already charged for it).
 *
 * Finished pictures live on the server, per account (GET /portal/playground/media, 2026-12-03), so
 * the history is the same on every device and survives a cleared browser. IndexedDB keeps only
 * what the server does not have: a picture still drawing when the page was reloaded, failed
 * attempts (with their request, for "try again"), and pictures saved before the server kept them.
 * Without IndexedDB (private mode, blocked storage) the server list still loads.
 */
const DB = 'sf-media'
const STORE = 'images'
const KEEP = 60

let dbPromise = null
function openDb() {
  if (dbPromise) return dbPromise
  dbPromise = new Promise((resolve) => {
    try {
      const req = indexedDB.open(DB, 1)
      req.onupgradeneeded = () => {
        const s = req.result.createObjectStore(STORE, { keyPath: 'id' })
        s.createIndex('user', 'userId')
      }
      req.onsuccess = () => resolve(req.result)
      req.onerror = () => resolve(null)
      req.onblocked = () => resolve(null)
    } catch { resolve(null) }
  })
  return dbPromise
}

async function dbPut(item) {
  const db = await openDb()
  if (!db) return
  const { fresh, ...rest } = item
  try { db.transaction(STORE, 'readwrite').objectStore(STORE).put(rest) } catch { /* storage full or blocked */ }
}

async function dbDelete(ids) {
  const db = await openDb()
  if (!db || !ids.length) return
  try {
    const s = db.transaction(STORE, 'readwrite').objectStore(STORE)
    ids.forEach((id) => s.delete(id))
  } catch { /* ignore */ }
}

async function dbLoad(userId) {
  const db = await openDb()
  if (!db) return []
  return new Promise((resolve) => {
    try {
      const req = db.transaction(STORE, 'readonly').objectStore(STORE).index('user').getAll(userId)
      req.onsuccess = () => resolve(req.result || [])
      req.onerror = () => resolve([])
    } catch { resolve([]) }
  })
}

/** A history row from the server as a card. */
const fromServer = (m, uid) => ({
  id: m.id, serverId: m.id, userId: uid, prompt: m.prompt, model: m.model, status: 'done', src: m.src,
  mime: m.mime, cost: m.cost, edited: m.edited, started: (m.created_at || 0) * 1000,
})

// --- in-memory state shared by every mounted ImageStudio ----------------------------------------------------------
const state = { userId: null, items: [], loading: null }
const live = new Set()          // ids whose request runs in this page load
const listeners = new Set()
let chargedHook = null           // the mounted studio's balance refresh, if any

function emit() { listeners.forEach((fn) => fn(state.items)) }

function setItems(items) {
  state.items = items.sort((a, b) => b.started - a.started)
  const extra = state.items.slice(KEEP).filter((i) => !i.serverId).map((i) => i.id)
  if (state.items.length > KEEP) { state.items = state.items.slice(0, KEEP); dbDelete(extra) }
  emit()
}

function patch(id, p) {
  let changed = null
  setItems(state.items.map((i) => (i.id === id ? (changed = { ...i, ...p }) : i)))
  if (!changed || changed.status === 'running') return
  if (changed.serverId) dbDelete([id])      // the server keeps it now
  else dbPut(changed)
}

async function ensureLoaded(userId) {
  const uid = String(userId || 'anon')
  if (state.userId === uid) return state.loading
  state.userId = uid
  state.items = []
  emit()
  const server = userId ? api.get('/portal/playground/media').then((r) => r.items || []).catch(() => null) : Promise.resolve([])
  state.loading = Promise.all([dbLoad(uid), server]).then(([saved, remote]) => {
    if (state.userId !== uid) return
    // A picture that was still drawing when the page was reloaded cannot be picked up again
    const restored = saved.map((i) => (i.status === 'running' && !live.has(i.id)
      ? { ...i, status: 'failed', interrupted: true, error: null }
      : i))
    restored.filter((i, k) => i.interrupted && saved[k].status === 'running').forEach(dbPut)
    const pictures = (remote || []).filter((m) => m.kind === 'image').map((m) => fromServer(m, uid))
    const onServer = new Set(pictures.map((p) => p.id))
    // Saved copies of server pictures are dropped (deleted on another device, or trimmed); when the
    // server could not be reached, what this browser has is shown instead.
    const local = restored.filter((i) => !(i.serverId && (remote ? true : onServer.has(i.serverId))))
    const mine = state.items.filter((i) => live.has(i.id) || (i.serverId && !onServer.has(i.serverId) && i.fresh))
    const all = [...mine, ...pictures.filter((p) => !mine.some((m) => m.serverId === p.id)), ...local.filter((i) => !mine.some((m) => m.id === i.id))]
    setItems(all)
  })
  return state.loading
}

export function useImageItems(userId, onCharged) {
  const [items, setLocal] = useState(state.items)
  useEffect(() => {
    listeners.add(setLocal)
    ensureLoaded(userId)
    setLocal(state.items)
    return () => { listeners.delete(setLocal) }
  }, [userId])
  useEffect(() => {
    chargedHook = onCharged || null
    return () => { if (chargedHook === onCharged) chargedHook = null }
  }, [onCharged])
  return items
}

export async function startImage({ userId, body, modelName, edited }) {
  await ensureLoaded(userId)
  const id = crypto.randomUUID?.() || String(Date.now())
  const item = { id, userId: state.userId, prompt: body.prompt, model: modelName, status: 'running',
    started: Date.now(), edited: Boolean(edited), request: body }  // request: what a retry sends again
  live.add(id)
  setItems([item, ...state.items])
  dbPut(item)                      // so a reload shows what happened to it
  try {
    const res = await fetch('/portal/playground/images', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json', 'X-SF-CSRF': '1' },
      body: JSON.stringify(body),
    })
    const data = await res.json().catch(() => null)
    if (!res.ok) {
      const err = new ApiError(res.status, data?.error?.code || 'error', data?.error?.message || `HTTP ${res.status}`)
      patch(id, { status: 'failed', error: err.message, code: res.status })
      return
    }
    const img = data?.data?.[0]
    const mime = img?.mime_type || 'image/png'
    // fresh: drawn in this page load, so the card plays the reveal (blurred -> sharp)
    patch(id, { status: 'done', request: null, fresh: true, mime,
      serverId: res.headers.get('X-SF-Media-Id') || null,
      src: img?.b64_json ? `data:${mime};base64,${img.b64_json}` : img?.url || null })
    const rid = res.headers.get('X-Request-Id')
    if (rid) {
      for (let k = 0; k < 6; k++) {
        const r = await api.get(`/portal/playground/receipt/${rid}`).catch(() => null)
        if (r?.ready) { patch(id, { cost: r.cost }); break }
        await new Promise((ok) => setTimeout(ok, 500 + k * 300))
      }
    }
    chargedHook?.()
  } catch {
    patch(id, { status: 'failed', error: null, network: true })
  } finally {
    live.delete(id)
  }
}

/** Send a failed picture's request again (same model, prompt, format and source picture). The failed
 * card gives way to the new one. `fallback` is the request for a card saved before requests were kept.
 * False when there is nothing to send. */
export function retryImage(id, fallback = null) {
  const item = state.items.find((i) => i.id === id)
  const body = item?.request || fallback
  if (!body || item.status !== 'failed') return false
  removeImage(id)
  startImage({ userId: state.userId, body, modelName: item.model, edited: Boolean(body.image) })
  return true
}

/** Removes a card; a picture the server keeps is deleted there too (on every device). */
export function removeImage(id) {
  const item = state.items.find((i) => i.id === id)
  setItems(state.items.filter((i) => i.id !== id))
  dbDelete([id])
  if (item?.serverId) {
    api.del(`/portal/playground/media/${item.serverId}`).catch((e) => {
      if (e?.status !== 404 && state.userId === item.userId) setItems([item, ...state.items])   // still there: show it again
    })
  }
}
