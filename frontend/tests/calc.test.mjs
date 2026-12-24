import test from 'node:test'
import assert from 'node:assert/strict'
import { monthly, toPos, toValue } from '../src/calc.js'

test('a month: requests x tokens x catalog price per million', () => {
  // 300 a day, 800 in and 250 out, 3 600 and 18 100 so'm per 1M (in micro-som)
  const b = monthly({ perDay: 300, tokensIn: 800, tokensOut: 250 }, { priceIn: 3600e6, priceOut: 18100e6 })
  assert.equal(b.requests, 9000)
  assert.equal(b.inTokens, 7_200_000)
  assert.equal(b.costIn, 25_920e6)
  assert.equal(b.costOut, 40_725e6)
  assert.equal(b.total, 66_645e6)
  assert.equal(b.each, b.total / 9000)
})

test('slider ends are the exact limits, and a preset lands on its own number', () => {
  const range = [10, 10_000]
  assert.equal(toValue(0, range), 10)
  assert.equal(toValue(100, range), 10_000)
  for (const v of [40, 80, 300]) assert.equal(toValue(toPos(v, range), range), v)
  assert.equal(toValue(toPos(12_000, [100, 100_000]), [100, 100_000]), 12_000)
})
