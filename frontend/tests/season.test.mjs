import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fxDefault, seasonAt, seasonOfMonth, seasonOverride, SEASONS } from '../src/season.js'

// The site dresses for the season in Tashkent (2026-12-09): snow in winter, apricot
// blossom in spring, warm light in summer, plane-tree leaves in autumn.

test('meteorological seasons by month', () => {
  const got = Array.from({ length: 12 }, (_, i) => seasonOfMonth(i + 1))
  assert.deepEqual(got, ['winter', 'winter', 'spring', 'spring', 'spring', 'summer',
    'summer', 'summer', 'autumn', 'autumn', 'autumn', 'winter'])
})

test('the season follows the calendar in Tashkent, not the visitor', () => {
  // 30 Nov 20:00 UTC is already 1 December 01:00 in Tashkent (UTC+5)
  assert.equal(seasonAt(new Date('2026-11-30T20:00:00Z')), 'winter')
  assert.equal(seasonAt(new Date('2026-11-30T18:00:00Z')), 'autumn')
  assert.equal(seasonAt(new Date('2027-02-28T18:59:00Z')), 'winter')
  assert.equal(seasonAt(new Date('2027-02-28T19:00:00Z')), 'spring')
})

test('?season= previews only a real season', () => {
  assert.equal(seasonOverride('?season=spring'), 'spring')
  assert.equal(seasonOverride('?x=1&season=autumn'), 'autumn')
  assert.equal(seasonOverride('?season=monsoon'), null)
  assert.equal(seasonOverride(''), null)
})

test('the falling layer respects reduced motion unless the visitor turned it on', () => {
  assert.equal(fxDefault(null, false), true)
  assert.equal(fxDefault(null, true), false)
  assert.equal(fxDefault('on', true), true)
  assert.equal(fxDefault('off', false), false)
})

test('every season has its colours, toggle label and icon', () => {
  const src = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../src')
  const css = fs.readFileSync(path.join(src, 'styles.css'), 'utf8')
  const toggle = fs.readFileSync(path.join(src, 'components/SeasonToggle.jsx'), 'utf8')
  for (const lang of ['uz', 'ru', 'en']) {
    const dict = fs.readFileSync(path.join(src, `i18n/${lang}.js`), 'utf8')
    for (const s of SEASONS) assert.match(dict, new RegExp(`'season\\.fx\\.${s}'`), `${lang}: ${s}`)
  }
  for (const s of SEASONS) {
    assert.match(toggle, new RegExp(`\\b${s}:`), `toggle icon for ${s}`)
    if (s !== 'winter') assert.match(css, new RegExp(`:root\\[data-season='${s}'\\] \\{[^}]*--season-p1`), `colours for ${s}`)
  }
})
