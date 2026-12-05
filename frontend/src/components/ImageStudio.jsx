import { translateText as tr, useLang as useLocaleRefresh, modelDescription } from '../i18n/index.jsx'
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { clearUnseen, useMediaActivity } from '../mediaActivity.js'
import { removeImage, retryImage, startImage, useImageItems } from '../imageStore.js'
import { fmtSom } from '../format.js'
import { IconImage, IconRefresh, IconSliders } from './icons.jsx'
import { Developing, ExpandButton, MediaViewer, RevealImage } from './MediaReveal.jsx'

/**
 * Playground images run as account-owned jobs. The gateway applies the same
 * routing and billing rules as the ordinary image generation and edit APIs.
 */
const MAX_IMAGE = 10 * 1024 * 1024
// One picture is billed as 1000 output tokens (the cluster's image usage)
const IMAGE_TOKENS = 1000
// Pictures drawn at once from this page (owner's call 2026-12-02): the server allows more per key
const MAX_PARALLEL = 2
// A picture usually takes 15–30 s: the developing stage is paced on this
const EXPECTED_MS = 25_000
const EXT = { 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif' }
const FORMATS = [
  ['1024x1024', '1:1'], ['1536x1024', '3:2'], ['1024x1536', '2:3'], ['1792x1024', '16:9'],
  ['1024x1792', '9:16'], ['1536x1152', '4:3'], ['1152x1536', '3:4'],
]

function Elapsed({ since }) {
  const [, tick] = useState(0)
  useEffect(() => { const id = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(id) }, [])
  return <b>{Math.max(0, Math.round((Date.now() - since) / 1000))} s</b>
}

const resolution = (m) => m?.capabilities?.image_resolution || ''
const canEdit = (m) => Boolean(m?.capabilities?.image_editing)
const imagePrice = (m) => (m ? (m.price_out_per_1m * IMAGE_TOKENS) / 1_000_000 : 0)

export default function ImageStudio({ models, userId, onCharged }) {
  useLocaleRefresh()
  const [model, setModel] = useState(models[0]?.id || '')
  const [prompt, setPrompt] = useState('')
  const [size, setSize] = useState('1024x1024')
  const [source, setSource] = useState(null)      // { dataUrl, name } — the picture to change (img2img)
  const [error, setError] = useState('')
  const items = useImageItems(userId, onCharged)   // { id, prompt, model, status, src?, error?, cost?, started, edited }
  const fileRef = useRef(null)
  const promptRef = useRef(null)
  const running = items.filter((i) => i.status === 'running').length
  const busy = running >= MAX_PARALLEL
  const current = models.find((m) => m.id === model) || models[0]
  const editing = Boolean(source) && canEdit(current)
  const [viewing, setViewing] = useState(null)    // the picture open in the viewer
  const closeViewer = useCallback(() => setViewing(null), [])
  const activity = useMediaActivity()
  const [search, setSearch] = useSearchParams()
  const openId = search.get('open')
  // Looking at the pictures clears the Playground badge for them
  useEffect(() => { clearUnseen('image') }, [activity.unseen.length])
  // ?open=<id> (the "ready" alert): that picture in the viewer as soon as the list has it
  useEffect(() => {
    if (!openId) return
    const item = items.find((i) => (i.serverId === openId || i.jobId === openId || i.id === openId) && i.src)
    if (!item) return
    setViewing(item)
    setSearch((prev) => { const next = new URLSearchParams(prev); next.delete('open'); return next }, { replace: true })
  }, [openId, items, setSearch])

  useEffect(() => { if (!models.some((m) => m.id === model) && models[0]) setModel(models[0].id) }, [models, model])

  function pickImage(e) {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    if (!/^image\/(png|jpeg|webp)$/.test(f.type)) { setError(tr('Faqat PNG, JPEG yoki WebP rasm.')); return }
    if (f.size > MAX_IMAGE) { setError(tr('Rasm 10 MB dan oshmasligi kerak.')); return }
    const reader = new FileReader()
    reader.onload = () => { setSource({ dataUrl: reader.result, name: f.name }); setError('') }
    reader.readAsDataURL(f)
  }

  function create(e) {
    e.preventDefault()
    const text = prompt.trim()
    if (!text || busy || !current) return
    const body = { model: current.id, prompt: text, size }
    if (editing) body.image = source.dataUrl
    setPrompt('')
    startImage({ userId, body, modelName: current.display_name || current.id, edited: editing })
  }

  // History from the server names the model by id; cards made here, by its display name
  const modelOf = (item) => models.find((x) => x.id === item.model) || models.find((x) => (x.display_name || x.id) === item.model)
  const modelName = (item) => { const m = modelOf(item); return m ? m.display_name || m.id : item.model }

  function retry(item) {
    if (busy) return
    // A card saved before requests were kept goes again with its model and the format chosen in
    // the form. Only an old edit cannot: its source picture was not kept.
    const m = modelOf(item)
    const fallback = m && !item.edited && item.prompt ? { model: m.id, prompt: item.prompt, size } : null
    if (retryImage(item.id, fallback)) return
    if (m) setModel(m.id)
    setPrompt(item.prompt || '')
    promptRef.current?.focus()
  }

  if (!models.length) return <div className="vs-empty">{tr('Hozircha rasm modeli yo‘q.')}</div>
  const price = imagePrice(current)
  return (
    <div className="vs">
      <form className="vs-form" onSubmit={create}>
        <div className="vs-head"><span className="vs-head__tile" aria-hidden="true"><IconSliders /></span><b>{tr('Rasm sozlamalari')}</b></div>
        <label className="pg-field">
          <span>{tr('Model')}</span>
          <select className="input" value={current?.id} onChange={(e) => setModel(e.target.value)}>
            {models.map((m) => (
              <option key={m.id} value={m.id}>{m.display_name || m.id}{resolution(m) ? ` · ${resolution(m)}` : ''}</option>
            ))}
          </select>
          {current && <small className="vs-hint">{modelDescription(current)}</small>}
        </label>
        <label className="pg-field">
          <span>{source ? tr('Nimani o‘zgartirish kerak') : tr('Tasvir')}</span>
          <textarea ref={promptRef} className="input" rows={5} maxLength={4000} value={prompt} onChange={(e) => setPrompt(e.target.value)}
            placeholder={source ? tr('Masalan: osmonni qizil qil, odamni olib tashla.')
              : tr('Masalan: tog‘ etagidagi yog‘och uy, tong tumanida, realistik surat.')} />
        </label>
        <div className="pg-field">
          <span>{tr('Asl rasm (ixtiyoriy)')}</span>
          {source
            ? <div className="vs-thumb"><img src={source.dataUrl} alt="" />
                <button type="button" className="btn btn--small btn--ghost" onClick={() => setSource(null)}>{tr('Olib tashlash')}</button></div>
            : <button type="button" className="btn btn--small" onClick={() => fileRef.current?.click()}>{tr('Rasm tanlash')}</button>}
          <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={pickImage} />
          {source && !canEdit(current) && <small className="vs-hint">{tr('Bu model rasmni tahrirlay olmaydi — boshqa modelni tanlang.')}</small>}
        </div>
        <div className="pg-field">
          <span>{tr('Format')}</span>
          <div className="vs-seg vs-seg--grid" role="radiogroup" aria-label={tr('Format')}>
            {FORMATS.map(([v, label]) => (
              <button key={v} type="button" role="radio" aria-checked={size === v} className={size === v ? 'is-on' : ''}
                onClick={() => setSize(v)}>{label}</button>
            ))}
          </div>
        </div>
        {error && <div className="pg-error" role="alert">{error}</div>}
        <button type="submit" className="btn btn--primary" disabled={busy || !prompt.trim() || (source && !canEdit(current))}>
          {busy ? tr('Chizilmoqda…')
            : <>{editing ? tr('Rasmni o‘zgartirish') : tr('Rasm yaratish')}{price > 0 && <> · {fmtSom(price)}</>}</>}
        </button>
        <small className="dim">{tr('Rasm odatda 15–30 soniyada tayyor bo‘ladi. 1K — taxminan 1024 px, 2K — 2048 px. Narx bitta rasm uchun; rasm chiqmasa pul yechilmaydi.')}</small>
      </form>
      <section className="vs-list" aria-label={tr('Rasmlar')}>
        <div className="vs-head"><span className="vs-head__tile" aria-hidden="true"><IconImage /></span><b>{tr('Rasmlar')}</b>{items.length > 0 && <small>{items.length}</small>}</div>
        {items.length === 0
          ? <div className="vs-empty"><span className="pg-hero" aria-hidden="true"><IconImage /></span>{tr('Tasvir yozing — tayyor rasm shu yerda paydo bo‘ladi.')}</div>
          : items.map((i) => (
            <article key={i.id} className={`vs-card vs-card--${i.status}`}>
              {i.status === 'done' && i.src
                ? <div className="vs-media">
                    <button type="button" className="vs-media__open" onClick={() => setViewing(i)} aria-label={tr('Kattaroq ko‘rish')}>
                      <RevealImage src={i.src} alt={i.prompt} fresh={i.fresh} />
                    </button>
                    <ExpandButton onClick={() => setViewing(i)} />
                  </div>
                : i.status === 'running'
                  ? <Developing sinceMs={i.started} expectedMs={EXPECTED_MS} queued={i.queuePhase === 'queued'} shape="is-square">
                      <span>{i.queuePhase === 'queued' ? tr('Navbatda') : tr('Chizilmoqda')} <Elapsed since={i.started} /></span>
                    </Developing>
                  : <div className="vs-stage is-square">
                      {i.interrupted
                        ? <p className="vs-error" role="alert">{tr('Sahifa yangilangani uchun natija olinmadi. Pul yechilgan bo‘lsa, rasm Sarf sahifasida ko‘rinadi.')}</p>
                        : <p className="vs-error" role="alert">{i.network ? tr('Tarmoq xatosi. Qayta urinib ko‘ring.') : i.error} {i.cost === 0 && tr('Pul yechilmadi.')}
                            {i.code === 402 && <> <Link to="/app/billing">{tr('Hisobni to‘ldirish')}</Link></>}</p>}
                    </div>}
              <div className="vs-meta">
                <p className="vs-prompt">{i.prompt}</p>
                <div className="vs-row">
                  <span>{modelName(i)}{i.cost != null && <> · {fmtSom(i.cost)}</>}</span>
                  <span className="vs-actions">
                    {i.src && <a href={i.src} download={`image-${i.id.replace(/^img_/, '').slice(0, 8)}.${EXT[i.mime] || (i.src.startsWith('data:image/jpeg') ? 'jpg' : 'png')}`}>{tr('Yuklab olish')}</a>}
                    {i.status === 'failed' && (
                      <button type="button" className="retry-btn" onClick={() => retry(i)} disabled={busy}>
                        <IconRefresh aria-hidden="true" /><span>{tr('Qayta urinish')}</span>
                      </button>)}
                    {i.status !== 'running' && <button type="button" className="link-btn" onClick={() => removeImage(i.id)}>{tr("O'chirish")}</button>}
                  </span>
                </div>
              </div>
            </article>
          ))}
      </section>
      <MediaViewer onClose={closeViewer} media={viewing && {
        kind: 'image', src: viewing.src, prompt: viewing.prompt,
        download: `image-${viewing.id.replace(/^img_/, '').slice(0, 8)}.${EXT[viewing.mime] || (viewing.src.startsWith('data:image/jpeg') ? 'jpg' : 'png')}`,
      }} />
    </div>
  )
}
