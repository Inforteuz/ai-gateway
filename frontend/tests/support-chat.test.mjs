import test from 'node:test'
import assert from 'node:assert/strict'
import { SUPPORT_TELEGRAM, dayKey, groupByDay, lastId, mergeMessages } from '../src/components/supportChat.js'

const m = (id, created_at = 1_764_000_000 + id) => ({ id, from: 'user', body: `m${id}`, created_at })

test('a poll and a send returning the same message show it once, in id order', () => {
  const cur = [m(1), m(3)]
  const next = mergeMessages(cur, [m(3), m(2), m(4)])
  assert.deepEqual(next.map((x) => x.id), [1, 2, 3, 4])
  assert.equal(mergeMessages(cur, []), cur)
  assert.equal(lastId(next), 4)
  assert.equal(lastId([]), 0)
})

test('messages are grouped by the Tashkent day', () => {
  // 18:59 UTC and 19:01 UTC fall on two days in Tashkent (UTC+5)
  const a = Date.UTC(2026, 11, 3, 18, 59) / 1000
  const b = Date.UTC(2026, 11, 3, 19, 1) / 1000
  assert.equal(dayKey(a), '2026-12-03')
  assert.equal(dayKey(b), '2026-12-04')
  const groups = groupByDay([m(1, a), m(2, a + 30), m(3, b)])
  assert.deepEqual(groups.map((g) => [g.day, g.items.length]), [['2026-12-03', 2], ['2026-12-04', 1]])
})

test('the Telegram link is the site bot, never a personal handle', () => {
  assert.equal(SUPPORT_TELEGRAM, 'https://t.me/sf_apibot')
})

import { shouldAlert, titled } from '../src/components/supportChat.js'

test('an alert fires once per new message and not inside that conversation', () => {
  const last = { id: 7, user_id: 3 }
  assert.equal(shouldAlert(last, 0, { pathname: '/app/keys' }), true)
  assert.equal(shouldAlert(last, 7, { pathname: '/app/keys' }), false)
  assert.equal(shouldAlert(null, 0, { pathname: '/app/keys' }), false)
  assert.equal(shouldAlert(last, 0, { pathname: '/app/support' }), false)
  assert.equal(shouldAlert(last, 0, { pathname: '/app/admin/support', search: '?u=3', admin: true }), false)
  assert.equal(shouldAlert(last, 0, { pathname: '/app/admin/support', search: '?u=4', admin: true }), true)
  assert.equal(shouldAlert(last, 0, { pathname: '/app/admin/support', admin: true }), true)
})

test('the tab title carries the unread count once', () => {
  assert.equal(titled('AI Gateway', 2), '(2) AI Gateway')
  assert.equal(titled('(2) AI Gateway', 5), '(5) AI Gateway')
  assert.equal(titled('(5) AI Gateway', 0), 'AI Gateway')
})
