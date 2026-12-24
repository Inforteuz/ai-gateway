import test from 'node:test'
import assert from 'node:assert/strict'
import { mark, plain, score, search } from '../src/components/quickSearch.js'

const pages = { key: 'pages', items: [
  { label: "Hisobni to'ldirish", words: 'topup balans' },
  { label: 'API kalitlar', words: 'key ключ' },
  { label: 'Umumiy ko‘rinish', words: 'dashboard' },
] }
const models = { key: 'models', onlyWhenTyping: true, items: [
  { label: 'Claude Opus 5.5', hint: 'claude-opus-5-5' }, { label: 'Claude Sonnet 5', hint: 'claude-sonnet-5' },
] }
const found = (q) => search([pages, models], q).flatMap((g) => g.items.map((i) => i.label))

test('apostrophes do not matter: o‘, o\', o', () => {
  assert.equal(plain("To‘ldirish"), plain("To'ldirish"))
  assert.deepEqual(found('toldirish'), ["Hisobni to'ldirish"])
  assert.deepEqual(found("ko'rinish"), ['Umumiy ko‘rinish'])
})

test('a page is found by a word in another language', () => {
  assert.deepEqual(found('ключ'), ['API kalitlar'])
  assert.deepEqual(found('balans'), ["Hisobni to'ldirish"])
})

test('a model is found when its name is typed in Cyrillic or on the wrong layout', () => {
  assert.deepEqual(found('опус'), ['Claude Opus 5.5'])
  assert.deepEqual(found('щзгы'), ['Claude Opus 5.5'])
  assert.deepEqual(found('соннет'), ['Claude Sonnet 5'])
})

test('every typed word has to fit, and the start of a name ranks first', () => {
  assert.deepEqual(found('claude 5.5'), ['Claude Opus 5.5'])
  assert.deepEqual(found('zzz'), [])
  assert.ok(score({ label: 'Kalitlar' }, 'kalit') > score({ label: 'API kalitlar' }, 'kalit'))
})

test('models stay out of the list until something is typed', () => {
  assert.deepEqual(search([pages, models], '  ').map((g) => g.key), ['pages'])
})

test('the matching part of a label is marked', () => {
  assert.deepEqual(mark('Claude Opus', 'opus'), ['Claude ', 'Opus', ''])
  assert.deepEqual(mark('Claude Opus', 'zz'), ['Claude Opus', '', ''])
})
