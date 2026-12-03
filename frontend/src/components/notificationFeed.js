const notifications = '/portal/account/notifications'

export async function getNotificationPage(api, cursor) {
  const result = await api.get(cursor ? `${notifications}?before=${encodeURIComponent(cursor)}` : notifications)
  return {
    items: result.items,
    cursor: result.next_cursor,
    unread: result.unread,
    fresh: result.items.filter((item) => !item.read).map((item) => item.id),
  }
}

export function markNotificationsRead(api, ids) {
  return api.post(`${notifications}/read`, ids ? { ids } : { all: true })
}
