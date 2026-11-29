import { translateText as tr, useLang as useLocaleRefresh, modelDescription } from '../i18n/index.jsx'
import { isVideoModel, isImageOnlyModel, isMediaModel } from '../site.js'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth } from '../auth.js'
import { ErrorNote, Loading, PageHead, useLoad } from '../components/ui.jsx'
import SpeedFigure from '../components/SpeedFigure.jsx'
import { IconCoins, IconImage, IconSearch } from '../components/icons.jsx'
import claudeMark from '../assets/brands/claude.svg?raw'
import gptMark from '../assets/brands/gpt.svg?raw'
import grokMark from '../assets/brands/grok.svg?raw'
import geminiMark from '../assets/brands/gemini.svg?raw'
import deepseekMark from '../assets/brands/deepseek.svg?raw'
import { MICRO, fmtNumber, fmtPrice } from '../format.js'

// Short hints: which model to pick when.
// Labels for model capabilities. Order matters: the most requested come first.
// Capabilities shown to the user. Internal details
// ("answer is verified", "third party") are DELIBERATELY absent here:
// they reveal how the system is built and don't help with choosing.
// The privacy note is given separately, in plain language, on the model page.
const CAP_TAGS = [
  ['vision', 'Rasmni ko\'radi'],
  ['file_input', 'Fayl o\'qiydi'],
  ['image_generation', 'Rasm yaratadi'],
  ['image_editing', 'Rasmni tahrirlaydi'],
  ['tool_calling', 'Agent rejimi'],
]

// The short label is derived from model data (not tied to the id, since models differ
// per deployment). The model's own description is shown as the hint.
const LONG_CONTEXT = 100_000
function hintOf(m) {
  const c = m.capabilities || {}
  let tag = ''
  if (!m.price_in_per_1m && !m.price_out_per_1m) tag = tr("Bepul")
  else if (c.conditional_verification) tag = 'Tekshiruvli'
  else if (c.image_generation) tag = tr("Rasm yaratadi")
  else if (c.tool_calling) tag = tr("Agent rejimi")
  else if ((m.context_window || 0) >= LONG_CONTEXT) tag = tr("Uzun kontekst")
  else if (c.reasoning_levels?.length) tag = 'Fikrlaydi'
  return { tag, hint: m.description || '' }
}


// Brand groups. The key is `family` as the API sends it; the label is the brand the
// model actually belongs to, which the catalog has named openly since 2026-11-29.
// `economy` is the low-price group: answers take longer, and the note says only that.
// Models with no family (pictures, clips) fall into the last group.
const FAMILY_LABELS = {
  claude: 'Claude',
  gpt: 'GPT',
  grok: 'Grok',
  gemini: 'Gemini',
  deepseek: 'DeepSeek',
  economy: 'Tejamkor',
}
const FAMILY_ORDER = ['claude', 'gpt', 'grok', 'gemini', 'deepseek', 'economy']
// Each brand's own mark (src/assets/brands, MIT-licensed files). Inline SVG, so the
// one-colour marks (GPT, Grok) take the text colour and stay visible in both themes.
const FAMILY_MARKS = { claude: claudeMark, gpt: gptMark, grok: grokMark, gemini: geminiMark, deepseek: deepseekMark }
function FamilyMark({ family }) {
  const svg = FAMILY_MARKS[family]
  if (svg) return <span className="fam-mark" aria-hidden="true" dangerouslySetInnerHTML={{ __html: svg }} />
  return <span className="fam-mark fam-mark--plain" aria-hidden="true">{family === 'economy' ? <IconCoins /> : <IconImage />}</span>
}
const FAMILY_NOTES = {
  economy: "Arzonroq narx, lekin javob biroz kechroq keladi. Tezlik muhim bo'lmagan vazifalar uchun mos.",
}

// Tabs by what the model makes. Upstream origin is deliberately not a filter.
const KINDS = [
  ['', 'Barchasi'],
  ['text', 'Matn'],
  ['image', 'Rasm'],
  ['video', 'Video'],
]
const kindOf = (m) => (isVideoModel(m) ? 'video' : isMediaModel(m) || isImageOnlyModel(m) ? 'image' : 'text')

const SORTS = [
  ['default', 'Tavsiya etilgan'],
  ['cheap', 'Avval arzoni'],
  ['fast', 'Avval tezi'],
]

export default function Catalog() {
  useLocaleRefresh()
  const { freeMode } = useAuth()
  // Speeds are live (median of recent requests); refresh so a slowdown shows up
  const { data, error, loading, reload } = useLoad(() => api.get('/portal/models'), [], { refreshMs: 60_000 })
  const bench = useLoad(() => api.get('/portal/benchmark'), [])
  const all = data?.items || []
  const limits = data?.limits
  const [q, setQ] = useState('')
  const [tag, setTag] = useState('')
  const [sort, setSort] = useState('default')
  const [kind, setKind] = useState('')

  const tags = useMemo(() => [...new Set(all.map((m) => hintOf(m).tag).filter(Boolean))], [all])

  const list = useMemo(() => {
    const needle = q.trim().toLowerCase()
    let out = all.filter((m) => {
      const h = hintOf(m)
      if (kind && kindOf(m) !== kind) return false
      if (tag && h.tag !== tag) return false
      if (!needle) return true
      return [m.display_name, m.id, m.description, m.description_ru, m.description_en, h.hint].filter(Boolean).some((t) => t.toLowerCase().includes(needle))
    })
    if (sort === 'cheap') out = [...out].sort((a, b) => (a.price_in_per_1m + a.price_out_per_1m) - (b.price_in_per_1m + b.price_out_per_1m))
    if (sort === 'fast') out = [...out].sort((a, b) => (a.measured?.typical_latency_ms ?? 1e9) - (b.measured?.typical_latency_ms ?? 1e9))
    return out
  }, [all, q, tag, sort, kind])

  // Brands keep their own section so a long catalog stays scannable. With the default
  // sort the brands keep a fixed order; with another sort a brand sits where its first
  // model lands, so "cheapest first" or "fastest first" moves whole brands too. The
  // family-less models (pictures, clips) always sit at the end.
  const groups = useMemo(() => {
    const by = new Map()
    for (const m of list) {
      const key = m.family || ''
      if (!by.has(key)) by.set(key, [])
      by.get(key).push(m)
    }
    const rank = (key) => {
      if (key === '') return Infinity
      const i = FAMILY_ORDER.indexOf(key)
      return i === -1 ? FAMILY_ORDER.length : i
    }
    const out = [...by.entries()].map(([key, items]) => ({ key, items }))
    return sort === 'default'
      ? out.sort((a, b) => rank(a.key) - rank(b.key))
      : out.sort((a, b) => (a.key === '' ? 1 : b.key === '' ? -1 : 0))
  }, [list, sort])

  return (
    <>
      <PageHead
        eyebrow={tr("API katalogi")}
        title={[tr("Modellar"), tr("va narxlar")]}
        lead={tr("Barcha mavjud modellar va ularning narxlari. Loyihangiz uchun eng mos modelni tanlang.")}
        action={
          <div className="note-card">
            <div>
              <b>{tr("Bitta API — ko'p imkoniyat")}</b>
              <p>{tr("Matn, kod, tahlil va ko'p bosqichli vazifalar uchun zamonaviy modellar.")}</p>
            </div>
          </div>
        }
      />
      <ErrorNote error={error} retry={reload} />
      {loading && !data && <Loading rows={4} />}

      {all.length > 0 && (
        <div className="cat-tabs" role="group" aria-label={tr("Model turi")}>
          {KINDS.map(([v, l]) => {
            const n = v ? all.filter((m) => kindOf(m) === v).length : all.length
            if (v && !n) return null
            return <button key={v || 'all'} type="button" aria-pressed={kind === v} className={kind === v ? 'is-on' : ''} onClick={() => setKind(v)}>{tr(l)} <i>{n}</i></button>
          })}
        </div>
      )}

      {all.length > 0 && (
        <div className="filter-bar">
          <label className="search-field">
            <IconSearch />
            <input className="input" value={q} onChange={(e) => setQ(e.target.value)}
                   placeholder={tr("Model nomi yoki tavsif bo'yicha qidirish...")} aria-label={tr("Modellarni qidirish")} />
          </label>
          <div className="chips" style={{ marginBottom: 0 }}>
            <button className={`chip ${tag === '' ? 'is-on' : ''}`} onClick={() => setTag('')}>{tr("Barchasi")}</button>
            {tags.map((t) => <button key={t} className={`chip ${tag === t ? 'is-on' : ''}`} onClick={() => setTag(t)}>{tr(t)}</button>)}
          </div>
          <select className="input" style={{ width: 'auto' }} value={sort} onChange={(e) => setSort(e.target.value)} aria-label={tr("Saralash")}>
            {SORTS.map(([v, l]) => <option key={v} value={v}>{tr(l)}</option>)}
          </select>
        </div>
      )}

      {all.length > 0 && list.length === 0 && (
        <div className="empty"><b>{tr("Mos model topilmadi")}</b><span>{tr("Qidiruv so'zini yoki filtrni o'zgartiring.")}</span></div>
      )}

      {groups.map(({ key, items }) => (
        <section key={key || 'other'}>
          <div className="fam-head">
            <FamilyMark family={key} />
            <h3>{key ? tr(FAMILY_LABELS[key] || key) : tr("Rasm va video")}</h3>
            <i>{items.length}</i>
          </div>
          {FAMILY_NOTES[key] && <p className="fam-note">{tr(FAMILY_NOTES[key])}</p>}
        <div className="price-list">
          {items.map((m) => {
            const h = hintOf(m)
            const b = (bench.data?.items || []).find((x) => x.id === m.id)
            const free = freeMode || (m.price_in_per_1m === 0 && m.price_out_per_1m === 0)
            return (
              <Link className="price-row price-row--link" key={m.id} to={`/app/catalog/${m.id}`}>
                <div style={{ minWidth: 0 }}>
                  <div className="hstack" style={{ gap: 9, marginBottom: 3 }}>
                    <span className="price-model">{tr(m.display_name)}</span>
                    {h.tag && <span className="tag tag--ok">{tr(h.tag)}</span>}
                    {m.maintenance && <span className="tag tag--warn">{tr("Texnik ishlar")}</span>}
                  </div>
                  <code>{m.id}</code>
                  <p className="muted small" style={{ marginTop: 7, maxWidth: '30rem' }}>{h.hint === m.description ? modelDescription(m) : tr(h.hint)}</p>
                  <div className="hstack" style={{ gap: 7, marginTop: 9 }}>
                    {CAP_TAGS.filter(([k, label]) => m.capabilities?.[k] && tr(label) !== h.tag).map(([k, label]) => <span className="tag" key={k}>{tr(label)}</span>)}
                    {m.capabilities?.reasoning_levels?.length > 0 && <span className="tag">{tr("Fikrlash:")} {m.capabilities.reasoning_levels.join(', ')}</span>}
                  </div>
                </div>
                {isMediaModel(m) ? (
                  /* Video and Image Pro: tokens and the text benchmark say nothing here; show the clip/picture
                     format, how long one takes and how often it comes out */
                  <div className="model-metrics">
                    <div className="mm">
                      <span className="mm-top">{tr("Format")}</span>
                      {isVideoModel(m)
                        ? <><b>8 s</b><span className="sub">720p</span></>
                        : <><b>{m.capabilities?.image_resolution || '—'}</b><span className="sub">{tr("rasm")}</span></>}
                    </div>
                    <div className="mm">
                      <span className="mm-top">{tr("Tayyorlanish vaqti")}</span>
                      <SpeedFigure measured={m.measured} />
                    </div>
                    <div className="mm">
                      <span className="mm-top">{tr("Muvaffaqiyat")}</span>
                      <b>{m.measured?.success_rate != null ? `${Math.round(m.measured.success_rate * 100)}%` : '—'}</b>
                      <span className="sub">{tr("(so‘nggi so‘rovlar)")}</span>
                    </div>
                  </div>
                ) : (
                <div className="model-metrics">
                  <div className="mm">
                    <span className="mm-top">{tr("Kontekst")}</span>
                    <b>{fmtNumber(m.context_window)}</b><span className="sub">{tr("token")}</span>
                  </div>
                  <div className="mm">
                    <span className="mm-top">{tr("Tezlik")}</span>
                    <SpeedFigure measured={m.measured} />
                  </div>
                  <div className="mm">
                    <span className="mm-top">{tr("Sinov natijasi")}</span>
                    <b>{tr(b ? `${Math.round(b.ratio * 100)}%` : '—')}</b><span className="sub">{tr("(bizning sinov)")}</span>
                  </div>
                </div>
                )}
                {isVideoModel(m) && !freeMode
                  ? (
                    <div className="price-figs">
                      <span className="price-figs__cap">{tr("Narx (1 klip uchun)")}</span>
                      <div><div><b>{fmtPrice(m.price_out_per_1m)}</b><span>{tr("8 soniya, 720p")}</span></div></div>
                    </div>
                  )
                  : isImageOnlyModel(m) && !freeMode
                  ? (
                    <div className="price-figs">
                      <span className="price-figs__cap">{tr("Narx (1 rasm uchun)")}</span>
                      <div><div><b>{fmtPrice(m.price_out_per_1m / 1000)}</b><span>{m.capabilities?.image_resolution === '2K' ? '2048 px' : '1024 px'}</span></div></div>
                    </div>
                  )
                  : free
                  ? <div className="price-figs"><div><div><b>{tr("Bepul")}</b><span>{tr(freeMode ? tr("hamkorlar uchun") : tr("limit bilan"))}</span></div></div></div>
                  : (
                    <div className="price-figs">
                      <span className="price-figs__cap">{tr("Narx (1M token uchun)")}</span>
                      <div>
                        <div><b>{fmtPrice(m.price_in_per_1m)}</b><span>{tr("Kiruvchi tokenlar")}</span></div>
                      </div>
                      <div>
                        <div><b>{fmtPrice(m.price_out_per_1m)}</b><span>{tr("Chiquvchi tokenlar")}</span></div>
                      </div>
                    </div>
                  )}
                <span className="price-row__go" aria-hidden="true">&rsaquo;</span>
              </Link>
            )
          })}
        </div>
        </section>
      ))}

      <div className="block">
        <div className="block-head"><h2>{tr("Narx qanday hisoblanadi")}</h2></div>
        <div className="panel price-explain">
          <ul className="price-rules">
            <li>{tr("Narx =")} <b>{tr("kirish tokenlar")}</b> {tr("× kirish narxi +")} <b>{tr("chiqish tokenlar")}</b> {tr("× chiqish narxi.")}</li>
            <li>{tr("So'rov boshida eng ko'p sarflanishi mumkin summa vaqtincha band qilinadi, javobdan keyin haqiqiy summa yechiladi.")}</li>
            <li>{tr("Model javob bermasa yoki xato qaytarsa, pul yechilmaydi.")}</li>
            <li>{tr("Ba'zi modellarda so'rov mazmuni javob tayyorlash uchun hamkor xizmatga ham yuboriladi. Matnlar bizda saqlanmaydi; qaysi modelda shundayligi model sahifasida yozilgan.")}</li>
            {limits && <li>{tr("Standart chegara: daqiqasiga")} {tr(limits.default_rpm)} {tr("ta so'rov, bir javobda ko'pi bilan")} {fmtNumber(limits.max_max_tokens)} {tr("token.")}</li>}
          </ul>
          {/* One average request, printed as a receipt: what each model would charge for it */}
          <div className="receipt price-explain__receipt">
            <div className="receipt-head"><b>{tr("Bitta so‘rov narxi")}</b><span>{tr("300 kirish + 500 chiqish token")}</span></div>
            {all.filter((m) => !isMediaModel(m)).map((m) => {
              const avg = (300 * (m.price_in_per_1m / MICRO) + 500 * (m.price_out_per_1m / MICRO)) / 1_000_000
              return <div className="rline" key={m.id}><span>{m.id}</span><span>{avg === 0 ? tr("bepul") : `~${fmtPrice(avg * MICRO)}`}</span></div>
            })}
          </div>
        </div>
      </div>
    </>
  )
}
