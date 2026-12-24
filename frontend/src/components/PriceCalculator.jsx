import { useEffect, useMemo, useRef, useState } from 'react'
import { DAYS, monthly, toPos, toValue } from '../calc.js'
import { fmtInt, fmtSom } from '../format.js'
import { translateText as tr, useLang, useT } from '../i18n/index.jsx'
import { reducedMotion } from '../motion.js'
import { isMediaModel } from '../site.js'
import { FAMILY_LABELS, familyGroups } from './Families.jsx'
import Rolling from './Rolling.jsx'

const RANGES = { perDay: [10, 10_000], tokensIn: [100, 100_000], tokensOut: [50, 10_000] }
const PRESETS = [
  { id: 'bot', perDay: 300, tokensIn: 800, tokensOut: 250 },
  { id: 'code', perDay: 80, tokensIn: 12_000, tokensOut: 1_500 },
  { id: 'docs', perDay: 40, tokensIn: 30_000, tokensOut: 900 },
]
const FIELDS = ['perDay', 'tokensIn', 'tokensOut']

/** What a month costs on a chosen model: the amount of work is set with sliders, the bill
 *  beside them is written at once, in the currency the page shows. */
export default function PriceCalculator({ models, initial }) {
  const t = useT()
  useLang()   // money follows the currency switch above
  const paid = useMemo(() => models.filter((m) => !isMediaModel(m) && (m.price_in_per_1m || m.price_out_per_1m)), [models])
  const [chosen, setChosen] = useState(null)
  const [pos, setPos] = useState(() => Object.fromEntries(FIELDS.map((f) => [f, toPos(PRESETS[0][f], RANGES[f])])))
  const [preset, setPreset] = useState(PRESETS[0].id)
  const [moving, setMoving] = useState(false)
  const raf = useRef(0)
  useEffect(() => () => cancelAnimationFrame(raf.current), [])

  const model = paid.find((m) => m.id === (chosen || initial)) || paid[0]
  if (!model) return null

  const names = { bot: tr('Telegram bot'), code: tr('Kod yordamchisi'), docs: tr('Hujjat tahlili') }
  const labels = { perDay: tr('Kuniga so‘rov'), tokensIn: tr('Bitta so‘rovda kirish tokeni'), tokensOut: tr('Bitta so‘rovda chiqish tokeni') }
  const values = Object.fromEntries(FIELDS.map((f) => [f, toValue(pos[f], RANGES[f])]))
  const bill = monthly(values, { priceIn: model.price_in_per_1m, priceOut: model.price_out_per_1m })

  // The sliders travel to the preset, so it is seen what an example consists of
  const pickPreset = (p) => {
    cancelAnimationFrame(raf.current)
    setPreset(p.id)
    const from = pos, to = Object.fromEntries(FIELDS.map((f) => [f, toPos(p[f], RANGES[f])]))
    if (reducedMotion()) { setPos(to); return }
    const t0 = performance.now()
    setMoving(true)
    const step = (now) => {
      const k = Math.min(1, Math.max(0, (now - t0) / 480)), e = 1 - (1 - k) ** 3
      setPos(Object.fromEntries(FIELDS.map((f) => [f, from[f] + (to[f] - from[f]) * e])))
      if (k < 1) raf.current = requestAnimationFrame(step)
      else setMoving(false)
    }
    raf.current = requestAnimationFrame(step)
  }
  const drag = (f, v) => {
    cancelAnimationFrame(raf.current)
    setMoving(true); setPreset(null)
    setPos((p) => ({ ...p, [f]: Number(v) }))
  }

  return (
    <div className="calc">
      <div className="calc-work">
        <div>
          <h3>{tr('Oyiga qancha chiqadi?')}</h3>
          <p className="muted">{tr('Ish hajmini belgilang, hisob shu zahoti yoziladi.')}</p>
        </div>
        <div className="seg calc-presets" role="group" aria-label={tr('Tayyor misollar')}>
          {PRESETS.map((p) => (
            <button key={p.id} type="button" className={preset === p.id ? 'is-on' : ''} aria-pressed={preset === p.id} onClick={() => pickPreset(p)}>{names[p.id]}</button>
          ))}
        </div>
        <label className="calc-field">
          <span>{t('receipt.model')}</span>
          <select className="input" value={model.id} onChange={(e) => { setMoving(false); setChosen(e.target.value) }}>
            {familyGroups(paid).map(([family, list]) => (
              <optgroup key={family || 'other'} label={family === 'economy' ? t('landing.famEconomy') : FAMILY_LABELS[family] || family || t('landing.famMedia')}>
                {list.map((m) => <option key={m.id} value={m.id}>{m.display_name || m.id}</option>)}
              </optgroup>
            ))}
          </select>
        </label>
        {FIELDS.map((f) => (
          <label className="calc-field" key={f}>
            <span>{labels[f]}<output>{fmtInt(values[f])}</output></span>
            <input type="range" min="0" max="100" step="0.5" value={pos[f]} style={{ '--at': `${pos[f]}%` }}
              aria-valuetext={fmtInt(values[f])} onChange={(e) => drag(f, e.target.value)}
              onPointerUp={() => setMoving(false)} onKeyUp={() => setMoving(false)} onBlur={() => setMoving(false)} />
          </label>
        ))}
      </div>
      <div className="calc-bill" aria-live="polite" aria-atomic="true">
        <div className="receipt">
          <div className="receipt-head"><b>{model.display_name || model.id}</b><span>{tr('{v0} kunlik hisob', { v0: DAYS })}</span></div>
          <div className="rline"><span>{tr('So‘rovlar')}</span><span>{fmtInt(bill.requests)}</span></div>
          <div className="rline"><span>{t('receipt.inTokens')}: {fmtInt(bill.inTokens)}</span><span>{fmtSom(bill.costIn)}</span></div>
          <div className="rline"><span>{t('receipt.outTokens')}: {fmtInt(bill.outTokens)}</span><span>{fmtSom(bill.costOut)}</span></div>
          <hr className="rsep" />
          <div className="rtotal"><span>{t('receipt.total')}</span><b><Rolling value={fmtSom(bill.total)} still={moving} /></b></div>
          <div className="rline"><span>{tr('Bitta so‘rov')}</span><span>≈ {fmtSom(bill.each)}</span></div>
        </div>
      </div>
    </div>
  )
}
