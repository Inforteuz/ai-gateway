// The docs page must describe what the backend really does. On 2026-12-03 it named a cache
// header that never existed (X-Cluster-Cache), a stale concurrency limit ("3 tagacha") and
// error codes without their real statuses. These checks read the backend sources directly.
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const here = path.dirname(new URL(import.meta.url).pathname)
const docs = fs.readFileSync(path.join(here, '../src/pages/Docs.jsx'), 'utf8')
const appDir = path.join(here, '../../backend/app')
const backend = fs.readdirSync(appDir).filter((f) => f.endsWith('.py'))
  .map((f) => fs.readFileSync(path.join(appDir, f), 'utf8')).join('\n')

// Rows of the ERRORS table: ['status', 'code, code', 'text']
const rows = [...docs.matchAll(/\['(\d{3})', '([a-z_, ]+)', /g)].map((m) => [m[1], m[2].split(', ')])

test('docs error table lists real codes with their real HTTP status', () => {
  assert.ok(rows.length >= 10, 'ERRORS table not found')
  // Statuses the backend raises each code with: ApiError(409, "code" / BillingError("code", ..., 429)
  const statuses = new Map()
  const add = (code, st) => statuses.set(code, new Set([...(statuses.get(code) || []), st]))
  for (const m of backend.matchAll(/ApiError\(\s*(\d{3}),\s*"([a-z_]+)"/g)) add(m[2], m[1])
  for (const m of backend.matchAll(/BillingError\(\s*"([a-z_]+)",[^)]*?(?:,\s*(\d{3}))?\)/g)) add(m[1], m[2] || '402')
  // Codes the gateway maps from an upstream reply (gateway.py, _upstream_error): status set there
  for (const [code, st] of [['upstream_rejected', '400'], ['model_busy', '503'], ['upstream_error', '502'], ['upstream_timeout', '504']]) add(code, st)
  // Body-limit middleware answers 413 without ApiError
  add('request_too_large', '413')
  for (const [status, codes] of rows) {
    for (const code of codes) {
      assert.ok(statuses.has(code), `${code}: not raised anywhere in backend/app`)
      assert.ok(statuses.get(code).has(status), `${code}: docs say ${status}, backend uses ${[...statuses.get(code)]}`)
    }
  }
})

test('docs headers exist in the backend', () => {
  for (const header of new Set(docs.match(/X-SF-[A-Za-z-]+/g))) {
    assert.ok(backend.includes(`"${header}"`), `${header} is never sent by the backend`)
  }
  assert.ok(!docs.includes('X-Cluster-Cache'), 'the cache header is X-SF-Cache')
})

test('limits come from the API, not hard-coded numbers', () => {
  assert.ok(docs.includes('limits?.per_key_concurrent'), 'per-key concurrency must come from /portal/models')
  assert.ok(!/3 tagacha/.test(docs))
  assert.ok(!/Model bitta/.test(docs), 'the gateway serves many models')
})

test('no "mijoz" in the docs text', () => {
  assert.ok(!/[Mm]ijoz/.test(docs))
})
