import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { fmtDateTime } from '../format.js'

// Admin-only strip; legend and tooltips use the short codes (no infrastructure names)
const TEXT = { up: 'Ishlagan', tunnel_down: "Tier 1 (GPU) bilan aloqa yo'q", ollama_down: 'Model xizmati javob bermagan', none: "Ma'lumot yo'q" }

/** 24-hour status strip: each segment is 10 minutes. */
export default function Timeline({ items }) {
  useLocaleRefresh()
  return (
    <div>
      <div className="timeline" role="img" aria-label={tr("Oxirgi 24 soat holati")}>
        {items.map((b) => <span key={b.t} className={`tl tl--${b.s}`} title={`${fmtDateTime(b.t)}: ${tr(TEXT[b.s] || TEXT.none)}`} />)}
      </div>
      <div className="legend">
        <span><i className="tl tl--up" /> {tr("Ishlagan")}</span>
        <span><i className="tl tl--tunnel_down" /> {tr("Tier 1 (GPU) bilan aloqa yo'q")}</span>
        <span><i className="tl tl--ollama_down" /> {tr("Model xizmati javob bermagan")}</span>
        <span><i className="tl tl--none" /> {tr("Ma'lumot yo'q")}</span>
      </div>
    </div>
  )
}
