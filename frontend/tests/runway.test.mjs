import test from 'node:test'
import assert from 'node:assert/strict'
import { runway, runwayLevel } from '../src/runway.js'

const days = (...costs) => costs.map((cost, i) => ({ date: `2026-12-${10 + i}`, cost }))

test('the pace is the last seven finished days; today is left out', () => {
  // eight days: seven of 100 and a today that has only just begun
  assert.deepEqual(runway(1000, 0, days(100, 100, 100, 100, 100, 100, 100, 1)), { perDay: 100, days: 10 })
  // older days do not count
  assert.equal(runway(1000, 0, days(9000, 100, 100, 100, 100, 100, 100, 100, 0)).days, 10)
})

test('money held by running requests is not counted, and debt is zero days', () => {
  const week = days(100, 100, 100, 100, 100, 100, 100, 0)
  assert.equal(runway(1000, 500, week).days, 5)
  assert.equal(runway(-50, 0, week).days, 0)
})

test('nothing spent means no pace, so no promise', () => {
  assert.equal(runway(1000, 0, days(0, 0, 0, 0, 0, 0, 0, 50)), null)
  assert.equal(runway(1000, 0, []), null)
})

test('the gauge warns in the last week and the last three days', () => {
  assert.equal(runwayLevel(30), '')
  assert.equal(runwayLevel(7), 'is-warn')
  assert.equal(runwayLevel(3), 'is-low')
})
