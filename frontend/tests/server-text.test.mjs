import test from 'node:test'
import assert from 'node:assert/strict'
import { fillTemplate } from '../src/i18n/serverText.js'
import uzExtra from '../src/i18n/uz-extra.js'
import enExtra from '../src/i18n/en-extra.js'
import ruExtra from '../src/i18n/ru-extra.js'

const fill = (template, vars) => template.replace(/\{(\w+)\}/g, (m, name) => (name in vars ? vars[name] : m))

test('values are read off a server message by its shape', () => {
  const shape = uzExtra['api.tpl.too_many_keys']
  const vars = fillTemplate(shape, 'Faol kalitlar soni 10 tadan oshmasligi kerak.')
  assert.deepEqual(vars, { max: '10' })
  assert.equal(fill(enExtra['api.tpl.too_many_keys'], vars), 'You can have at most 10 active keys.')
  assert.equal(fill(ruExtra['api.tpl.too_many_keys'], vars), 'Активных ключей может быть не больше 10.')
})

test('a message of another shape is not read', () => {
  assert.equal(fillTemplate(uzExtra['api.tpl.too_many_keys'], 'Kalit topilmadi.'), null)
  assert.equal(fillTemplate('Hech qanday qiymatsiz matn.', 'Hech qanday qiymatsiz matn.'), null)
  assert.equal(fillTemplate(undefined, 'x'), null)
})

test('brackets, dots and spaces in the shape are literal', () => {
  const vars = fillTemplate(uzExtra['api.tpl.external_unreachable'], "Tashqi provayderga ulanib bo'lmadi (ConnectTimeout).")
  assert.deepEqual(vars, { error: 'ConnectTimeout' })
  assert.deepEqual(fillTemplate(uzExtra['api.tpl.amount_too_small'], "Eng kam to'ldirish   summasi 10 000 so'm."), { amount: '10 000' })
  assert.deepEqual(fillTemplate(uzExtra['api.tpl.cluster_error'], 'BK javobi: HTTP 502.'), { gateway: 'BK', status: '502' })
})

test('every server shape reads back what it writes, in all three languages', () => {
  const shapes = Object.keys(uzExtra).filter((k) => k.startsWith('api.tpl.'))
  assert.ok(shapes.length >= 14)
  for (const key of shapes) {
    const names = [...uzExtra[key].matchAll(/\{(\w+)\}/g)].map((m) => m[1])
    const vars = Object.fromEntries(names.map((n, i) => [n, `v${i}x`]))
    assert.deepEqual(fillTemplate(uzExtra[key], fill(uzExtra[key], vars)), vars, key)
    for (const dict of [enExtra, ruExtra]) assert.ok(!/\{\w+\}/.test(fill(dict[key], vars)), key)
  }
})
