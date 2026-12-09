import { useEffect, useRef, useSyncExternalStore } from 'react'
import { useLocation } from 'react-router-dom'
import { currentSeason, fxEnabled, subscribeFx } from '../season.js'

// The season's falling layer: one fixed canvas over the page that never takes a click.
// Winter snows, spring drops apricot petals, summer floats warm motes upward,
// autumn drops plane-tree leaves. Colours come from the --season-p1..3 tokens, so
// light and dark themes each get a readable shade. It stops when the tab is hidden,
// is thinner inside the panel, and is off by default for reduced-motion visitors.

const TAU = Math.PI * 2

// Particles per px² of viewport, and a ceiling.
const PLAN = {
  winter: { per: 1 / 7000, max: 190 },
  spring: { per: 1 / 24000, max: 48 },
  summer: { per: 1 / 26000, max: 42 },
  autumn: { per: 1 / 30000, max: 30 },
}

const rand = (a, b) => a + Math.random() * (b - a)

function rgb(color) {
  const m = /^#([0-9a-f]{6})$/i.exec(String(color).trim())
  if (!m) return [255, 255, 255]
  const n = parseInt(m[1], 16)
  return [n >> 16, (n >> 8) & 255, n & 255]
}

function readColors() {
  const cs = getComputedStyle(document.documentElement)
  return ['--season-p1', '--season-p2', '--season-p3'].map((k) => cs.getPropertyValue(k).trim() || '#ffffff')
}

// A soft round flake / mote, drawn once per colour and then only scaled.
function makeSprite(color, soft) {
  const c = document.createElement('canvas')
  c.width = c.height = 48
  const g = c.getContext('2d')
  const [r, gr, b] = rgb(color)
  const grad = g.createRadialGradient(24, 24, 0, 24, 24, 24)
  grad.addColorStop(0, `rgba(${r},${gr},${b},1)`)
  grad.addColorStop(soft ? 0.18 : 0.38, `rgba(${r},${gr},${b},0.9)`)
  grad.addColorStop(soft ? 0.5 : 0.62, `rgba(${r},${gr},${b},0.25)`)
  grad.addColorStop(1, `rgba(${r},${gr},${b},0)`)
  g.fillStyle = grad
  g.fillRect(0, 0, 48, 48)
  return c
}

// A plane-tree (chinor) leaf: five lobes on a unit circle, a notch for the stem.
function leafPath() {
  const p = new Path2D()
  const N = 56
  for (let i = 0; i <= N; i++) {
    const th = (i / N) * TAU
    const r = 0.52 + 0.48 * Math.pow(Math.abs(Math.cos(2.5 * (th + Math.PI / 2))), 0.75)
    const x = Math.cos(th) * r
    const y = Math.sin(th) * r * 0.95
    if (i) p.lineTo(x, y)
    else p.moveTo(x, y)
  }
  p.closePath()
  return p
}

function spawn(season, w, h, initial) {
  const z = rand(0.25, 1) // depth: far and slow … near and fast
  const p = { z, x0: rand(-20, w + 20), x: 0, y: initial ? rand(-0.1 * h, h) : rand(-40, -10), phase: rand(0, TAU), c: (Math.random() * 3) | 0 }
  if (season === 'winter') {
    Object.assign(p, { r: 0.8 + z * 2.6, vy: 16 + z * 46, sway: 6 + z * 18, freq: rand(0.4, 1.1), a: 0.35 + z * 0.6 })
  } else if (season === 'spring') {
    Object.assign(p, { r: 3 + z * 4.5, vy: 14 + z * 30, sway: 18 + z * 30, freq: rand(0.5, 1.1), rot: rand(0, TAU), vrot: rand(-1.2, 1.2), flip: rand(0.8, 2), a: 0.55 + z * 0.4 })
  } else if (season === 'summer') {
    Object.assign(p, { r: 1.2 + z * 2.6, vy: -(5 + z * 12), sway: 8 + z * 14, freq: rand(0.2, 0.6), tw: rand(0.8, 2.2), a: 0.25 + z * 0.5 })
    if (!initial) p.y = h + rand(10, 40)
  } else {
    Object.assign(p, { r: 6 + z * 7, vy: 20 + z * 34, sway: 30 + z * 50, freq: rand(0.35, 0.8), rot: rand(0, TAU), vrot: rand(-0.9, 0.9), flip: rand(0.6, 1.6), a: 0.6 + z * 0.35 })
  }
  return p
}

function createSky(canvas, season) {
  const ctx = canvas.getContext('2d')
  if (!ctx) return { setOn() {}, setDensity() {}, destroy() {} }
  const plan = PLAN[season] || PLAN.winter
  const leaf = season === 'autumn' ? leafPath() : null
  let w = 0
  let h = 0
  let dpr = 1
  let parts = []
  let colors = []
  let sprites = []
  let density = 1
  let on = false
  let raf = 0
  let last = 0
  let t = 0
  let stopAt = 0

  const target = () => Math.round(Math.min(plan.max, w * h * plan.per) * density * (w < 720 ? 0.6 : 1))
  const fill = () => {
    const n = target()
    while (parts.length < n) parts.push(spawn(season, w, h, true))
    if (parts.length > n) parts.length = n
  }
  const recolor = () => {
    colors = readColors()
    sprites = colors.map((c) => makeSprite(c, season === 'summer'))
  }
  const resize = () => {
    dpr = Math.min(window.devicePixelRatio || 1, 1.5)
    w = window.innerWidth
    h = window.innerHeight
    canvas.width = Math.round(w * dpr)
    canvas.height = Math.round(h * dpr)
    fill()
  }

  const step = (dt) => {
    // A slow, changing breeze; summer air barely moves.
    const wind = season === 'summer' ? Math.sin(t * 0.05) * 4 : Math.sin(t * 0.07) * 12 + Math.sin(t * 0.31) * 4
    for (let i = 0; i < parts.length; i++) {
      const p = parts[i]
      p.y += p.vy * dt
      p.x0 += wind * p.z * dt
      if (p.x0 < -60) p.x0 += w + 120
      else if (p.x0 > w + 60) p.x0 -= w + 120
      p.x = p.x0 + Math.sin(t * p.freq + p.phase) * p.sway
      if (p.vy > 0 ? p.y > h + 24 : p.y < -24) parts[i] = spawn(season, w, h, false)
    }
  }

  const draw = () => {
    ctx.setTransform(1, 0, 0, 1, 0, 0)
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    for (const p of parts) {
      if (season === 'winter' || season === 'summer') {
        const a = season === 'summer' ? p.a * (0.55 + 0.45 * Math.sin(t * p.tw + p.phase)) : p.a
        const s = p.r * (season === 'summer' ? 5 : 3.2)
        ctx.globalAlpha = a
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
        ctx.drawImage(sprites[p.c], p.x - s / 2, p.y - s / 2, s, s)
      } else {
        // Turn in the plane and tumble: squash along the piece's own x axis.
        const sx = 0.22 + 0.78 * Math.abs(Math.cos(t * p.flip + p.phase))
        const ang = p.rot + t * p.vrot
        const c = Math.cos(ang)
        const s = Math.sin(ang)
        const k = dpr * p.r
        ctx.globalAlpha = p.a
        ctx.fillStyle = colors[p.c]
        ctx.setTransform(k * c * sx, k * s * sx, -k * s, k * c, dpr * p.x, dpr * p.y)
        if (season === 'spring') {
          ctx.beginPath()
          ctx.ellipse(0, 0, 1, 0.8, 0, 0, TAU)
          ctx.fill()
        } else {
          ctx.fill(leaf)
          ctx.strokeStyle = colors[p.c]
          ctx.lineWidth = 0.12
          ctx.beginPath()
          ctx.moveTo(0, 0.45)
          ctx.lineTo(0, 1.08)
          ctx.stroke()
        }
      }
    }
    ctx.globalAlpha = 1
  }

  const frame = (now) => {
    raf = 0
    const dt = last ? Math.min(0.05, (now - last) / 1000) : 1 / 60
    last = now
    t += dt
    step(dt)
    draw()
    if (!on && now >= stopAt) {
      ctx.setTransform(1, 0, 0, 1, 0, 0)
      ctx.clearRect(0, 0, canvas.width, canvas.height)
      return
    }
    if (!document.hidden) raf = requestAnimationFrame(frame)
  }
  const start = () => {
    if (raf || document.hidden) return
    last = 0
    raf = requestAnimationFrame(frame)
  }
  const stop = () => {
    if (raf) cancelAnimationFrame(raf)
    raf = 0
  }

  const onVisible = () => {
    if (document.hidden) stop()
    else if (on || performance.now() < stopAt) start()
  }
  let resizeTimer = 0
  const onResize = () => {
    clearTimeout(resizeTimer)
    resizeTimer = setTimeout(resize, 120)
  }
  const themeWatch = new MutationObserver(recolor)
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-season'] })
  const darkQuery = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null
  darkQuery?.addEventListener?.('change', recolor)
  window.addEventListener('resize', onResize)
  document.addEventListener('visibilitychange', onVisible)
  recolor()
  resize()

  return {
    setOn(value) {
      on = value
      canvas.classList.toggle('is-on', value)
      if (value) start()
      else stopAt = performance.now() + 800 // the canvas fades out (CSS), then the loop ends
    },
    setDensity(value) {
      density = value
      fill()
    },
    destroy() {
      stop()
      clearTimeout(resizeTimer)
      themeWatch.disconnect()
      darkQuery?.removeEventListener?.('change', recolor)
      window.removeEventListener('resize', onResize)
      document.removeEventListener('visibilitychange', onVisible)
    },
  }
}

export default function SeasonSky() {
  const on = useSyncExternalStore(subscribeFx, fxEnabled, () => false)
  const inPanel = useLocation().pathname.startsWith('/app')
  const canvasRef = useRef(null)
  const sky = useRef(null)

  useEffect(() => {
    const s = createSky(canvasRef.current, currentSeason())
    sky.current = s
    return () => { s.destroy(); sky.current = null }
  }, [])
  // Inside the panel people read tables and logs: a third of the density.
  useEffect(() => { sky.current?.setDensity(inPanel ? 0.35 : 1) }, [inPanel])
  useEffect(() => { sky.current?.setOn(on) }, [on])

  return <canvas ref={canvasRef} className="season-sky" aria-hidden="true" />
}
