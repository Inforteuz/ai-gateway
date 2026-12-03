import assert from 'node:assert/strict'
import test from 'node:test'
import { getNotificationPage, markNotificationsRead } from '../src/components/notificationFeed.js'

test('older notifications use the cursor and only unread items on the page are marked', async () => {
  const items = [{ id: 2, read: true }, { id: 1, read: false }]
  const calls = []
  const api = {
    get: async (path) => { calls.push(path); return { items, unread: 1 } },
    post: async (path, body) => { calls.push([path, body]); return { unread: 0 } },
  }
  const page = await getNotificationPage(api, '40:3')
  assert.deepEqual(page, { items, cursor: undefined, unread: 1, fresh: [1] })
  assert.deepEqual(await markNotificationsRead(api, page.fresh), { unread: 0 })
  await markNotificationsRead(api)
  assert.deepEqual(calls, [
    '/portal/account/notifications?before=40%3A3',
    ['/portal/account/notifications/read', { ids: [1] }],
    ['/portal/account/notifications/read', { all: true }],
  ])
})
