// Matching for the quick search. No React here, so tests/quick-search.test.mjs can import it.

/** Lower case, one apostrophe, no doubled spaces: "To‘ldirish" is found by "to'ldirish" and "toldirish". */
export const plain = (s) => String(s || '').toLowerCase().replace(/[‘’ʻʼ`´']/g, '').replace(/\s+/g, ' ').trim()

// Model names are Latin, but people type "опус", and forget to switch the keyboard: "щзгы".
const RU_KEYS = 'йцукенгшщзхъфывапролджэячсмитьбю', EN_KEYS = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
const swap = (s, from, to) => [...s].map((c) => (from.includes(c) ? to[from.indexOf(c)] : c)).join('')
const LATIN = { а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ж: 'j', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'x', ц: 's', ч: 'ch', ш: 'sh', ы: 'i', э: 'e', ю: 'yu', я: 'ya', қ: 'q', ғ: 'g', ҳ: 'h', ў: 'o' }
const latin = (s) => [...s].map((c) => LATIN[c] ?? c).join('')

/** What was typed, and what may have been meant by it. */
export function readings(query) {
  const q = String(query || '').toLowerCase()
  return [...new Set([q, latin(q), swap(q, RU_KEYS, EN_KEYS), swap(q, EN_KEYS, RU_KEYS)].map(plain))].filter(Boolean)
}

/** How well `query` fits an item, 0 when it does not. Every typed word must be found. */
export function score(item, query) {
  // the query as typed wins over a guess about it
  return Math.max(0, ...readings(query).map((q, i) => { const s = fit(item, q); return s && i ? s / 2 : s }))
}

function fit(item, query) {
  const label = plain(item.label), rest = plain(`${item.hint || ''} ${item.words || ''}`)
  let total = 0
  for (const word of query.split(' ')) {
    const at = label.indexOf(word)
    if (at === 0) total += 100
    else if (at > 0 && /[\s\-.(/]/.test(label[at - 1])) total += 70
    else if (at > 0) total += 40
    else if (rest.split(' ').some((w) => w.startsWith(word))) total += 25
    else if (rest.includes(word)) total += 10
    else return 0
  }
  // of two equal fits the shorter name is the closer one
  return total ? total - Math.min(label.length, 60) / 100 : 0
}

/** Groups with only their fitting items, best first; the group with the best item leads. */
export function search(groups, query, perGroup = 6) {
  if (!plain(query)) return groups.filter((g) => !g.onlyWhenTyping && g.items.length)
  return groups
    .map((g) => {
      const hits = g.items.map((item) => [score(item, query), item]).filter(([s]) => s > 0).sort((a, b) => b[0] - a[0])
      return { ...g, best: hits[0]?.[0] || 0, items: hits.slice(0, perGroup).map(([, item]) => item) }
    })
    .filter((g) => g.items.length)
    .sort((a, b) => b.best - a.best)
}

/** [before, match, after] around the first typed word inside a label, for highlighting. */
export function mark(label, query) {
  const word = String(query || '').trim().split(/\s+/)[0]
  const at = word ? label.toLowerCase().indexOf(word.toLowerCase()) : -1
  return at < 0 ? [label, '', ''] : [label.slice(0, at), label.slice(at, at + word.length), label.slice(at + word.length)]
}
