// Reading the values out of a server message that has numbers or names in it.
//
// "Faol kalitlar soni 10 tadan oshmasligi kerak." cannot be a dictionary key, so the dictionary
// holds its shape, "Faol kalitlar soni {max} tadan oshmasligi kerak." (`api.tpl.<code>`), and
// the message in another language is that key's translation with the values put back.

const norm = (text) => text.replace(/\s+/g, ' ').trim()
const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** `{name: value}` read off `message` by `shape`, or null when the message is not of that shape. */
export function fillTemplate(shape, message) {
  if (typeof shape !== 'string' || typeof message !== 'string') return null
  const names = []
  const pattern = norm(shape).split(/(\{\w+\})/g).map((part) => {
    const m = /^\{(\w+)\}$/.exec(part)
    if (!m) return escape(part)
    names.push(m[1])
    return '(.+?)'
  }).join('')
  if (!names.length) return null
  const found = new RegExp(`^${pattern}$`).exec(norm(message))
  return found ? Object.fromEntries(names.map((name, i) => [name, found[i + 1]])) : null
}
