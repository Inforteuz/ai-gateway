import { translateText as tr, useLang as useLocaleRefresh, modelDescription } from '../i18n/index.jsx'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { fmtSom } from '../format.js'
import { IconRefresh, IconVideo, IconSliders } from './icons.jsx'
import { Developing, RevealVideo } from './MediaReveal.jsx'

/**
 * Playground video tab: the same jobs as POST /v1/videos, through the portal session
 * (routes_playground.py) and paid from the user's balance. A clip renders in about a
 * minute (Pro takes longer: the frame rate is raised afterwards), so each job is a card
 * that polls its status and turns into a player when the clip is ready.
 *
 * The list is the account's history on the server (GET /portal/playground/media, 2026-12-03):
 * the same on every device, kept past the day a clip file lives. localStorage only remembers
 * jobs made before the server kept them, and holds the list while the server is out of reach.
 */
const MAX_IMAGE = 10 * 1024 * 1024
const POLL_MS = 4000
const KEEP = 60

function loadJobs(key) {
  try { return JSON.parse(localStorage.getItem(key) || '[]').slice(0, KEEP) } catch { return [] }
}
function saveJobs(key, jobs) {
  try { localStorage.setItem(key, JSON.stringify(jobs.slice(0, KEEP).map(({ preview, fresh, ...j }) => j))) } catch { /* storage blocked */ }
}

function Elapsed({ since }) {
  const [, tick] = useState(0)
  useEffect(() => { const id = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(id) }, [])
  const s = Math.max(0, Math.round(Date.now() / 1000 - since))
  return <b>{Math.floor(s / 60)}:{String(s % 60).padStart(2, '0')}</b>
}

// A clip takes about a minute (Pro longer, a 5-second model a few minutes): the developing stage
// is paced on this
const EXPECTED_MS = 75_000

/** A server history row as a job card. */
const fromServer = (m) => ({
  id: m.id, status: m.status, prompt: m.prompt, model: m.model, modelId: m.model, size: m.size,
  withImage: m.edited, created_at: m.created_at, cost: m.cost, hasClip: m.has_clip, error: m.error || null, server: true,
})

function JobCard({ job, name, onRetry, onRemove, busy }) {
  useLocaleRefresh()
  // A Playground clip is kept with the history; older ones only as the day-long job file
  const src = job.hasClip ? `/portal/playground/media/${job.id}/content` : `/portal/playground/videos/${job.id}/content`
  const portrait = job.size === '720x1280'
  return (
    <article className={`vs-card vs-card--${job.status}`}>
      {job.status === 'completed' ? (
        <div className="vs-media"><RevealVideo src={src} fresh={job.fresh} portrait={portrait} /></div>
      ) : job.status === 'failed' ? (
        <div className={`vs-stage ${portrait ? 'is-portrait' : ''}`}>
          <p className="vs-error" role="alert">{tr('Video yaratilmadi.')} {tr('Pul yechilmadi.')}</p>
        </div>
      ) : (
        <Developing sinceMs={job.created_at * 1000} expectedMs={EXPECTED_MS} shape={portrait ? 'is-portrait' : ''}>
          <span className="vs-bar" aria-hidden="true" />
          <span>{job.status === 'queued' ? tr('Navbatda') : tr('Tayyorlanmoqda')} <Elapsed since={job.created_at} /></span>
          <small>{tr('O‘rtacha 1 daqiqa')}</small>
        </Developing>
      )}
      <div className="vs-meta">
        <p className="vs-prompt">{job.prompt}</p>
        <div className="vs-row">
          <span>{name}{job.status === 'completed' && job.cost > 0 && <> · {fmtSom(job.cost)}</>}</span>
          <span className="vs-actions">
            {job.status === 'completed' && <a href={src} download={`${job.id}.mp4`}>{tr('Yuklab olish')}</a>}
            {job.status === 'failed' && (
              <button type="button" className="retry-btn" onClick={() => onRetry(job)} disabled={busy}>
                <IconRefresh aria-hidden="true" /><span>{tr('Qayta urinish')}</span>
              </button>)}
            {(job.status === 'completed' || job.status === 'failed') && (
              <button type="button" className="link-btn" onClick={() => onRemove(job)}>{tr("O'chirish")}</button>)}
          </span>
        </div>
      </div>
    </article>
  )
}

export default function VideoStudio({ models, userId, onCharged }) {
  useLocaleRefresh()
  const storeKey = `pg-video:${userId || 'anon'}`
  const [model, setModel] = useState(models[0]?.id || '')
  const [prompt, setPrompt] = useState('')
  const [size, setSize] = useState('1280x720')
  const [image, setImage] = useState(null)        // { dataUrl, name }
  const [jobs, setJobs] = useState(() => loadJobs(storeKey))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const fileRef = useRef(null)
  const promptRef = useRef(null)
  const current = models.find((m) => m.id === model) || models[0]

  useEffect(() => { saveJobs(storeKey, jobs) }, [jobs, storeKey])
  // The account's history from the server; jobs this browser knows that the server does not
  // (made before it kept them) stay below it
  useEffect(() => {
    let alive = true
    if (!userId) return undefined
    api.get('/portal/playground/media').then((r) => {
      if (!alive) return
      const clips = (r.items || []).filter((m) => m.kind === 'video').map(fromServer)
      const ids = new Set(clips.map((c) => c.id))
      setJobs((list) => [
        ...clips.map((c) => ({ ...c, fresh: list.find((j) => j.id === c.id)?.fresh })),
        ...list.filter((j) => !ids.has(j.id) && !j.server),
      ].sort((a, b) => b.created_at - a.created_at).slice(0, KEEP))
    }).catch(() => { /* the saved list stays */ })
    return () => { alive = false }
  }, [userId])
  useEffect(() => { if (!models.some((m) => m.id === model) && models[0]) setModel(models[0].id) }, [models, model])

  // Poll every unfinished job; stop when none is left
  const active = jobs.filter((j) => j.status === 'queued' || j.status === 'in_progress').map((j) => j.id).join(',')
  useEffect(() => {
    if (!active) return undefined
    const id = setInterval(async () => {
      for (const vid of active.split(',')) {
        try {
          const r = await api.get(`/portal/playground/videos/${vid}`)
          const done = r.status === 'completed'
          // fresh: finished while the page is open, so the card plays the reveal (blurred -> sharp)
          setJobs((list) => list.map((j) => (j.id === vid ? { ...j, status: r.status, error: r.error?.message || null,
            ...(done ? { fresh: true, hasClip: j.server ? true : j.hasClip } : {}) } : j)))
          if (r.status === 'completed' || r.status === 'failed') onCharged?.()
        } catch { /* a missed poll is retried */ }
      }
    }, POLL_MS)
    return () => clearInterval(id)
  }, [active, onCharged])

  function pickImage(e) {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (!/^image\/(png|jpeg|webp)$/.test(f.type)) { setError(tr('Faqat PNG, JPEG yoki WebP rasm.')); return }
    if (f.size > MAX_IMAGE) { setError(tr('Rasm 10 MB dan oshmasligi kerak.')); return }
    const reader = new FileReader()
    reader.onload = () => { setImage({ dataUrl: reader.result, name: f.name }); setError('') }
    reader.readAsDataURL(f)
  }

  // replaces: the failed job a retry stands in for
  async function submit(body, name, replaces = null) {
    setBusy(true)
    setError('')
    try {
      const r = await api.post('/portal/playground/videos', body)
      // server: the server keeps it in the history (the Playground records every clip it queues)
      const job = { id: r.id, status: r.status, prompt: body.prompt, model: name, modelId: body.model,
        size: body.size, withImage: Boolean(body.input_reference), server: true,
        created_at: r.created_at || Math.round(Date.now() / 1000) }
      setJobs((list) => [job, ...list.filter((j) => j.id !== replaces)].slice(0, KEEP))
      onCharged?.()
      return true
    } catch (err) {
      setError(err.message)
      return false
    } finally {
      setBusy(false)
    }
  }

  async function create(e) {
    e.preventDefault()
    if (!prompt.trim() || busy || !current) return
    const body = { model: current.id, prompt: prompt.trim(), size }
    if (image && takesImage) body.input_reference = image.dataUrl
    if (await submit(body, current.display_name || current.id)) setPrompt('')
  }

  // A failed clip goes again as it was (an older one finds its model by name). Only a clip that
  // started from a picture comes back into the form: the picture was not kept.
  function retry(job) {
    if (busy) return
    const m = models.find((x) => x.id === job.modelId) || models.find((x) => (x.display_name || x.id) === job.model)
    if (m && job.prompt && !job.withImage && m.capabilities?.video_image_required !== true) {
      submit({ model: m.id, prompt: job.prompt, size: job.size || size }, job.model, job.id)
      return
    }
    if (m) setModel(m.id)
    if (job.size) setSize(job.size)
    setPrompt(job.prompt || '')
    promptRef.current?.focus()
  }

  async function remove(job) {
    setJobs((list) => list.filter((j) => j.id !== job.id))
    if (!job.server) return
    try { await api.del(`/portal/playground/media/${job.id}`) } catch (e) {
      if (e?.status !== 404) setJobs((list) => [job, ...list].sort((a, b) => b.created_at - a.created_at))   // still there
    }
  }
  const nameOf = (job) => {
    const m = models.find((x) => x.id === job.modelId) || models.find((x) => (x.display_name || x.id) === job.model)
    return m ? m.display_name || m.id : job.model
  }

  if (!models.length) {
    return <div className="vs-empty">{tr('Hozircha video modeli yo‘q.')}</div>
  }
  const price = current ? current.price_out_per_1m : 0
  // Some clip models take no first frame and render a shorter clip (catalog capabilities)
  const takesImage = current?.capabilities?.video_image_input !== false
  // ...and some start only from one: the first frame, or a reference for the subject
  const needsImage = takesImage && current?.capabilities?.video_image_required === true
  const imageKind = current?.capabilities?.video_image_kind
  const seconds = current?.capabilities?.video_seconds || 8
  return (
    <div className="vs">
      <form className="vs-form" onSubmit={create}>
        <div className="vs-head"><span className="vs-head__tile" aria-hidden="true"><IconSliders /></span><b>{tr('Video sozlamalari')}</b></div>
        <label className="pg-field">
          <span>{tr('Model')}</span>
          <select className="input" value={current?.id} onChange={(e) => setModel(e.target.value)}>
            {models.map((m) => <option key={m.id} value={m.id}>{m.display_name || m.id}</option>)}
          </select>
          {current && <small className="vs-hint">{modelDescription(current)}</small>}
        </label>
        <label className="pg-field">
          <span>{tr('Tasvir')}</span>
          <textarea ref={promptRef} className="input" rows={5} maxLength={4000} value={prompt} onChange={(e) => setPrompt(e.target.value)}
            placeholder={tr('Masalan: quyosh botayotgan sohilda to‘lqinlar, kamera sekin chapga suriladi.')} />
        </label>
        <div className="pg-field">
          <span>{tr('Format')}</span>
          <div className="vs-seg" role="radiogroup" aria-label={tr('Format')}>
            {[['1280x720', '16:9'], ['720x1280', '9:16']].map(([v, label]) => (
              <button key={v} type="button" role="radio" aria-checked={size === v} className={size === v ? 'is-on' : ''}
                onClick={() => setSize(v)}>{label}</button>
            ))}
          </div>
        </div>
        {takesImage && <div className="pg-field">
          <span>{imageKind === 'reference' ? tr('Namuna rasm') : needsImage ? tr('Birinchi kadr') : tr('Birinchi kadr (ixtiyoriy)')}</span>
          {needsImage && <small className="vs-hint">{imageKind === 'reference'
            ? tr('Video shu rasmdagi qahramon yoki buyum bilan yaratiladi.')
            : tr('Video shu rasmdan boshlanadi.')}</small>}
          {image
            ? <div className="vs-thumb"><img src={image.dataUrl} alt="" /><button type="button" className="btn btn--small btn--ghost" onClick={() => setImage(null)}>{tr('Olib tashlash')}</button></div>
            : <button type="button" className="btn btn--small" onClick={() => fileRef.current?.click()}>{tr('Rasm tanlash')}</button>}
          <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={pickImage} />
        </div>}
        {error && <div className="pg-error" role="alert">{error}{/402|mablag|balance/i.test(error) && <> <Link to="/app/billing">{tr('Hisobni to‘ldirish')}</Link></>}</div>}
        <button type="submit" className="btn btn--primary" disabled={busy || !prompt.trim() || (needsImage && !image)}>
          {busy ? tr('Yuborilmoqda…') : <>{tr('Video yaratish')} · {fmtSom(price)}</>}
        </button>
        <small className="dim">{seconds === 8
          ? tr('8 soniyalik klip, o‘rtacha 1 daqiqada tayyor bo‘ladi (Pro biroz uzoqroq). Narx bitta klip uchun; video chiqmasa pul yechilmaydi.')
          : tr('5 soniyalik klip, 720p, bir necha daqiqada tayyor bo‘ladi. Narx bitta klip uchun; video chiqmasa pul yechilmaydi.')}</small>
      </form>
      <section className="vs-list" aria-label={tr('Videolar')}>
        <div className="vs-head"><span className="vs-head__tile" aria-hidden="true"><IconVideo /></span><b>{tr('Videolar')}</b>{jobs.length > 0 && <small>{jobs.length}</small>}</div>
        {jobs.length === 0
          ? <div className="vs-empty"><span className="pg-hero" aria-hidden="true"><IconVideo /></span>{tr('Tasvir yozing — tayyor klip shu yerda paydo bo‘ladi.')}</div>
          : jobs.map((j) => <JobCard key={j.id} job={j} name={nameOf(j)} onRetry={retry} onRemove={remove} busy={busy} />)}
      </section>
    </div>
  )
}
