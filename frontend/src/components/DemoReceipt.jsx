import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useSite } from '../auth.js'
import { MICRO, fmtInt, fmtPrice, fmtSom } from '../format.js'
import { MODEL_PLACEHOLDER } from '../site.js'
import { reducedMotion } from '../motion.js'
import { useT } from '../i18n/index.jsx'

// Prompt texts live in the dictionaries under `receipt.sample.<id>`.
const SAMPLES = [
  { tin: 12, tout: 38, id: 'a91f3c' },
  { tin: 21, tout: 17, id: '3be07d' },
  { tin: 14, tout: 186, id: 'c5d2e8' },
]
const START_BALANCE = 50_000 * MICRO
const cost = (tokens, per1m) => Math.ceil((tokens * per1m) / MICRO)

const LINE_MS = 290      // one line feed
const CHAR_MS = 26       // the prompt is printed letter by letter
const REST_MS = 4600     // how long a finished receipt stays before the next one
const PROMPT_LINE = 2

/** One receipt coming out of the printer: `[data-line]` elements are fed out one by one, then
 *  the paper is torn off. The whole receipt is laid out from the start and hidden below the
 *  slot, so nothing on the page moves while it prints. */
function Paper({ sample, still, waiting, last, onDone, priceIn, priceOut, model, free, ornament }) {
  useLocaleRefresh()
  const site = useSite()
  const t = useT()
  const ref = useRef(null)
  const [line, setLine] = useState(-1)
  const [typed, setTyped] = useState(still ? Infinity : 0)
  const [phase, setPhase] = useState(still ? 'torn' : 'print')
  const [offset, setOffset] = useState(null)
  const done = useRef(onDone)
  done.current = onDone
  const prompt = t(`receipt.sample.${sample.id}`)

  useEffect(() => {
    if (still || waiting) return undefined
    const count = ref.current.querySelectorAll('[data-line]').length
    const timers = []
    const at = (ms, fn) => timers.push(setTimeout(fn, ms))
    let ms = 160
    for (let i = 0; i < count; i++) {
      const k = i
      at(ms, () => setLine(k))
      ms += LINE_MS
      if (i === PROMPT_LINE) {
        for (let c = 1; c <= prompt.length; c++) { const n = c; at(ms + c * CHAR_MS, () => setTyped(n)) }
        ms += prompt.length * CHAR_MS + 260
      }
    }
    at(ms + 120, () => setPhase('torn'))
    if (!last) {
      at(ms + REST_MS, () => setPhase('leaving'))
      at(ms + REST_MS + 380, () => done.current())
    }
    return () => timers.forEach(clearTimeout)
  }, [still, waiting, last, prompt])

  // How far the paper still sits below the slot: everything under the line printed last
  useLayoutEffect(() => {
    const paper = ref.current
    const lines = paper.querySelectorAll('[data-line]')
    const el = lines[line]
    setOffset(still || line === lines.length - 1 ? 0
      : el ? Math.max(0, paper.offsetHeight - (el.offsetTop + el.offsetHeight + 12)) : null)
  }, [line, still])

  const cin = free ? 0 : cost(sample.tin, priceIn), cout = free ? 0 : cost(sample.tout, priceOut), total = cin + cout
  return (
    <div ref={ref} className={`printer-paper is-${phase}`} aria-hidden="true"
      style={{ '--below': offset == null ? 'calc(100% + 40px)' : `${offset}px` }}>
      {ornament}
      <div className="receipt">
        <div className="receipt-head" data-line><b>{tr(site.brand_name)}</b><span>{t('receipt.title')}</span></div>
        <div className="rline" data-line><span>{t('receipt.model')}</span><span>{tr(model)}</span></div>
        <div data-line>
          <div className="rline"><span>{t('receipt.prompt')}</span><span /></div>
          <div className="receipt-prompt">
            {/* the unprinted rest keeps its place, so the box never changes height */}
            {prompt.slice(0, typed)}<span style={{ visibility: 'hidden' }}>{prompt.slice(typed)}</span>
          </div>
        </div>
        <div className="rline rline--item" data-line>
          <div className="rline"><span>{t('receipt.inTokens')}</span><span>{fmtInt(sample.tin)}</span></div>
          {!free && <div className="rline rcalc"><span>{fmtInt(sample.tin)} x {fmtPrice(priceIn)} / 1M</span><span>{fmtSom(cin)}</span></div>}
        </div>
        <div className="rline rline--item" data-line>
          <div className="rline"><span>{t('receipt.outTokens')}</span><span>{fmtInt(sample.tout)}</span></div>
          {!free && <div className="rline rcalc"><span>{fmtInt(sample.tout)} x {fmtPrice(priceOut)} / 1M</span><span>{fmtSom(cout)}</span></div>}
        </div>
        <div data-line>
          <hr className="rsep" />
          <div className="rtotal"><span>{tr(free ? t('receipt.payment') : t('receipt.total'))}</span><b>{tr(free ? t('receipt.free') : fmtSom(total))}</b></div>
          {!free && <div className="rline" style={{ marginTop: 6 }}><span>{t('receipt.left')}</span><span>{fmtSom(START_BALANCE - total)}</span></div>}
        </div>
        <div className="rfoot" data-line>{t('receipt.foot')} req_{tr(sample.id)}</div>
      </div>
    </div>
  )
}

/**
 * The product's own proof: what a request costs, printed as a receipt. It prints each sample
 * once and rests on the last; `feed` adds the printer's button, which prints another one.
 * `ornament` rides on the paper's top edge (what the season leaves there).
 */
export default function DemoReceipt({ priceIn, priceOut, model = MODEL_PLACEHOLDER, free = false, feed = false, ornament }) {
  useLocaleRefresh()
  const t = useT()
  const [still] = useState(reducedMotion)
  const [run, setRun] = useState(0)
  const [seen, setSeen] = useState(still)
  const ref = useRef(null)
  const sample = SAMPLES[run % SAMPLES.length]

  // On a phone the printer is below the first screen: it starts when it is seen
  useEffect(() => {
    if (seen) return undefined
    if (typeof IntersectionObserver === 'undefined') { setSeen(true); return undefined }
    const io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) setSeen(true) }, { threshold: 0.2 })
    io.observe(ref.current)
    return () => io.disconnect()
  }, [seen])

  const total = free ? 0 : cost(sample.tin, priceIn) + cost(sample.tout, priceOut)
  return (
    <div className="printer" ref={ref}>
      <div className="printer-window" role="img" aria-label={t('receipt.aria', { in: sample.tin, out: sample.tout, total: free ? t('receipt.free') : t('receipt.totalAmount', { amount: fmtSom(total) }) })}>
        <Paper key={run} sample={sample} still={still} waiting={!seen} last={run >= SAMPLES.length - 1} onDone={() => setRun((r) => r + 1)}
          priceIn={priceIn} priceOut={priceOut} model={model} free={free} ornament={ornament} />
      </div>
      <div className="printer-slot">
        {feed && (
          <button type="button" onClick={() => setRun((r) => r + 1)} title={tr('Yana bitta chek')} aria-label={tr('Yana bitta chek')} />
        )}
      </div>
    </div>
  )
}
