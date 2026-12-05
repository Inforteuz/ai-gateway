// Support chat helpers shared by the user's chat and the admin inbox (no React here, so
// node tests can import it).

/** The second way to reach support: the site's bot, which relays to the owner without showing
 *  the owner's own Telegram (owner's call 2026-12-05: no personal handle on the site). */
export const SUPPORT_TELEGRAM = 'https://t.me/sf_apibot'

export const MESSAGE_MAX = 2000

/** Adds `incoming` to `current`, dropping duplicates and keeping id order. A poll and a
 *  send can both return the same message; the list must show it once. */
export function mergeMessages(current, incoming) {
  if (!incoming?.length) return current
  const byId = new Map(current.map((m) => [m.id, m]))
  for (const m of incoming) byId.set(m.id, m)
  return [...byId.values()].sort((a, b) => a.id - b.id)
}

/** The newest id in a list (0 when empty): the `after` cursor of the next poll. */
export const lastId = (messages) => (messages.length ? messages[messages.length - 1].id : 0)

/** Day key in Tashkent time, for the date chips between messages. */
export function dayKey(ts) {
  return new Date((ts + 5 * 3600) * 1000).toISOString().slice(0, 10)
}

/** Splits the list into [{day, items}] groups, oldest first. */
export function groupByDay(messages) {
  const out = []
  for (const m of messages) {
    const day = dayKey(m.created_at)
    const last = out[out.length - 1]
    if (last && last.day === day) last.items.push(m)
    else out.push({ day, items: [m] })
  }
  return out
}

// Sidebar badge: the chat page reports the count it has just read, so the badge clears at
// once instead of at the next poll.
const EVENT = 'sf-support-unread'
export function announceUnread(count) {
  try { window.dispatchEvent(new CustomEvent(EVENT, { detail: count })) } catch { /* tests */ }
}
export function onUnread(fn) {
  const handler = (e) => fn(e.detail)
  window.addEventListener(EVENT, handler)
  return () => window.removeEventListener(EVENT, handler)
}

/** Whether a newly seen unread message deserves an alert: it is newer than the last one
 *  alerted about, and the reader is not already looking at that conversation. */
export function shouldAlert(last, alertedId, { pathname = '', search = '', admin = false } = {}) {
  if (!last || last.id <= alertedId) return false
  if (admin) return !(pathname === '/app/admin/support' && new URLSearchParams(search).get('u') === String(last.user_id))
  return pathname !== '/app/support'
}

/** The page title with an "(n) " unread prefix (or without one when n is 0). */
export function titled(title, n) {
  const base = String(title || '').replace(/^\(\d+\) /, '')
  return n > 0 ? `(${n}) ${base}` : base
}
