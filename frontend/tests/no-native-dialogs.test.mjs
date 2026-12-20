import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

// The browser's own confirm() / alert() / prompt() boxes are never used (owner's call
// 2026-12-20): they show "Подтвердите действие на smartface.uz" as their title, ignore the
// theme and the interface language. Ask with useDialog() from components/ui.jsx instead:
//   const ok = await dialog.confirm(text, { okLabel, danger })
//   const value = await dialog.prompt(text, { title, defaultValue })

const src = path.resolve(path.dirname(new URL(import.meta.url).pathname), '../src')

function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(dir, e.name)
    if (e.isDirectory()) return files(p)
    return /\.(jsx?|tsx?)$/.test(e.name) ? [p] : []
  })
}

test('no native confirm, alert or prompt in the app', () => {
  const found = []
  for (const f of files(src)) {
    fs.readFileSync(f, 'utf8').split('\n').forEach((line, i) => {
      const code = line.replace(/\/\/.*$/, '')
      if (/(^|[^.\w])(window\.)?(confirm|alert|prompt)\s*\(/.test(code)) found.push(`${path.relative(src, f)}:${i + 1}`)
    })
  }
  assert.deepEqual(found, [], `use useDialog() instead of the browser's box: ${found.join(', ')}`)
})
