import { kickActivity } from './mediaActivity.js'
import { useEffect, useState } from 'react'
import { api, ApiError } from './api.js'

// Finished images and active jobs belong to the account. IndexedDB keeps legacy
// cards and local upload drafts that may need the same submission ID on retry.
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

const fromJob = (job, uid) => ({
  id: job.id, jobId: job.id, operationId: job.operation_id, userId: uid, model: job.model,
  prompt: job.prompt, edited: Boolean(job.edited), queuePhase: job.status,
  status: job.status === 'completed' && job.media ? 'done' : job.status === 'failed' || job.status === 'completed' ? 'failed' : 'running',
  started: (job.started_at || job.created_at) * 1000, src: job.media?.src, mime: job.media?.mime,
  serverId: job.media?.id, cost: job.cost,
  error: job.error ? new ApiError(job.status_code, job.error.code, job.error.message).message : null,
  code: job.status_code,
})

// --- in-memory state shared by every mounted ImageStudio ----------------------------------------------------------
const state = { userId: null, items: [], loading: null }
const live = new Set()          // ids whose request runs in this page load
const listeners = new Set()
let chargedHook = null           // the mounted studio's balance refresh, if any

function emit() { listeners.forEach((fn) => fn(state.items)) }

function setItems(items) {
  const byPicture = new Set()
  const sorted = items.sort((a, b) => Number(Boolean(b.fresh)) - Number(Boolean(a.fresh)))
  state.items = sorted.filter((item) => {
    if (!item.serverId) return true
    if (byPicture.has(item.serverId)) return false
    byPicture.add(item.serverId)
    return true
  }).sort((a, b) => b.started - a.started)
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
  const jobs = userId ? api.get('/portal/playground/images/jobs').then((r) => r.items || []).catch(() => []) : Promise.resolve([])
  state.loading = Promise.all([dbLoad(uid), server, jobs]).then(async ([saved, remote, pending]) => {
    if (state.userId !== uid) return
    const remoteOperations = new Set(pending.map((job) => job.operation_id))
    const localByOperation = new Map(saved.filter((i) => i.operationId).map((i) => [i.operationId, i]))
    const reattached = pending.filter((job) => job.status !== 'completed')
      .map((job) => ({ ...localByOperation.get(job.operation_id), ...fromJob(job, uid) }))
    const completedOperations = new Set(pending.filter((job) => job.status === 'completed').map((job) => job.operation_id))
    dbDelete(saved.filter((i) => completedOperations.has(i.operationId)).map((i) => i.id))
    const restored = saved.filter((i) => !remoteOperations.has(i.operationId)).map((i) => (
      i.status === 'running' && !i.jobId && !live.has(i.id)
        ? { ...i, status: 'failed', interrupted: !i.operationId, network: Boolean(i.operationId) }
        : i))
    restored.filter((i) => i.interrupted || i.network).forEach(dbPut)
    const pictures = (remote || []).filter((m) => m.kind === 'image').map((m) => fromServer(m, uid))
    const onServer = new Set(pictures.map((p) => p.id))
    const recentlyFinished = pending.filter((job) => job.status === 'completed' && localByOperation.has(job.operation_id)
      && !onServer.has(job.media_id))
    const finished = await Promise.all(recentlyFinished.map((job) =>
      api.get(`/portal/playground/images/jobs/${job.id}`).catch(() => null)))
    if (state.userId !== uid) return
    pictures.push(...finished.filter((job) => job?.media).map((job) => fromJob(job, uid)))
    // Saved copies of server pictures are dropped (deleted on another device, or trimmed); when the
    // server could not be reached, what this browser has is shown instead.
    const local = restored.filter((i) => !(i.serverId && (remote ? true : onServer.has(i.serverId))))
    const mine = state.items.filter((i) => live.has(i.id) || (i.serverId && !onServer.has(i.serverId) && i.fresh))
    const visible = [
      ...mine, ...pictures.filter((p) => !mine.some((m) => m.serverId === p.serverId)),
      ...reattached.filter((i) => !mine.some((m) => m.operationId === i.operationId)),
      ...local.filter((i) => !onServer.has(i.serverId) && !mine.some((m) => m.id === i.id)),
    ]
    setItems(visible)
    visible.filter((i) => i.status === 'running' && i.jobId && !live.has(i.id))
      .forEach((i) => followJob(i.id, i.jobId, uid))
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

async function followJob(id, jobId, uid) {
  live.add(id)
  try {
    while (state.userId === uid && state.items.some((i) => i.id === id && i.status === 'running')) {
      await new Promise((resolve) => setTimeout(resolve, 1500))
      if (state.userId !== uid) return
      try {
        const job = await api.get(`/portal/playground/images/jobs/${jobId}`)
        if (state.userId !== uid) return
        const snapshot = fromJob(job, uid)
        if (snapshot.status !== 'running') {
          patch(id, { ...snapshot, id, fresh: snapshot.status === 'done', request: snapshot.status === 'done' ? null : state.items.find((i) => i.id === id)?.request })
          chargedHook?.()
          return
        }
        patch(id, { queuePhase: snapshot.queuePhase, started: snapshot.started })
      } catch (error) {
        if (state.userId !== uid) return
        if (error?.status === 401 || error?.status === 404) {
          patch(id, { status: 'failed', interrupted: true })
          return
        }
      }
    }
  } finally {
    live.delete(id)
  }
}

function imageOperationId() {
  if (crypto.randomUUID) return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export async function startImage({ userId, body, modelName, edited, operationId = null }) {
  await ensureLoaded(userId)
  const uid = String(userId || 'anon')
  if (state.userId !== uid) return
  const id = imageOperationId()
  const operation = operationId || id
  const item = { id, operationId: operation, userId: uid, prompt: body.prompt, model: modelName,
    status: 'running', queuePhase: 'queued', started: Date.now(), edited: Boolean(edited), request: body }
  live.add(id)
  setItems([item, ...state.items])
  dbPut(item)
  try {
    const job = await api.post('/portal/playground/images/jobs', { ...body, operation_id: operation })
    kickActivity()
    if (state.userId !== uid) return
    const snapshot = fromJob(job, uid)
    patch(id, { ...snapshot, id, request: snapshot.status === 'done' ? null : body, fresh: snapshot.status === 'done' })
    if (snapshot.status === 'running') {
      // Persist the small job reference once the server owns the uploaded image.
      dbPut({ ...item, ...snapshot, id, request: body.image ? null : body })
      await followJob(id, job.id, uid)
    } else {
      chargedHook?.()
    }
  } catch (error) {
    if (state.userId !== uid) return
    patch(id, { status: 'failed', network: !error?.status, error: error?.status ? error.message : null,
      code: error?.status, cost: error?.status ? 0 : undefined })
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
  startImage({ userId: state.userId, body, modelName: item.model, edited: Boolean(body.image),
    operationId: item.network && !item.jobId ? item.operationId : null })
  return true
}

/** Removes a card; a picture the server keeps is deleted there too (on every device). */
export function removeImage(id) {
  const item = state.items.find((i) => i.id === id)
  setItems(state.items.filter((i) => i.id !== id))
  dbDelete([id])
  const path = item?.serverId ? `/portal/playground/media/${item.serverId}`
    : item?.jobId && item.status === 'failed' ? `/portal/playground/images/jobs/${item.jobId}` : null
  if (path) {
    api.del(path).catch((e) => {
      if (e?.status !== 404 && state.userId === item.userId) setItems([item, ...state.items])   // still there: show it again
    })
  }
}
