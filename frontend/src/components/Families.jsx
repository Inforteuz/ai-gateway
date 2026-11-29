// Model families (brand groups), shared by the catalog and the playground.
// The key is `family` as the API sends it; the label is the brand the model belongs to.
// `economy` is the low-price group: answers take longer, and the note says only that.
// Models with no family (pictures, clips) fall into the last group.
import { IconCoins, IconImage } from './icons.jsx'
import claudeMark from '../assets/brands/claude.svg?raw'
import gptMark from '../assets/brands/gpt.svg?raw'
import grokMark from '../assets/brands/grok.svg?raw'
import geminiMark from '../assets/brands/gemini.svg?raw'
import deepseekMark from '../assets/brands/deepseek.svg?raw'

export const FAMILY_LABELS = {
  claude: 'Claude',
  gpt: 'GPT',
  grok: 'Grok',
  gemini: 'Gemini',
  deepseek: 'DeepSeek',
  economy: 'Tejamkor',
}
export const FAMILY_ORDER = ['claude', 'gpt', 'grok', 'gemini', 'deepseek', 'economy']

// Each brand's own mark (src/assets/brands, MIT-licensed files). Inline SVG, so the
// one-colour marks (GPT, Grok) take the text colour and stay visible in both themes.
const FAMILY_MARKS = { claude: claudeMark, gpt: gptMark, grok: grokMark, gemini: geminiMark, deepseek: deepseekMark }

export function FamilyMark({ family, small = false }) {
  const cls = `fam-mark${small ? ' fam-mark--sm' : ''}`
  const svg = FAMILY_MARKS[family]
  if (svg) return <span className={cls} aria-hidden="true" dangerouslySetInnerHTML={{ __html: svg }} />
  return <span className={`${cls} fam-mark--plain`} aria-hidden="true">{family === 'economy' ? <IconCoins /> : <IconImage />}</span>
}

/** [[family, models], ...] in the fixed brand order; unknown families after, family-less last. */
export function familyGroups(items) {
  const groups = new Map()
  for (const m of items) {
    const key = m.family || ''
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(m)
  }
  const rank = (key) => {
    if (!key) return FAMILY_ORDER.length + 1
    const i = FAMILY_ORDER.indexOf(key)
    return i === -1 ? FAMILY_ORDER.length : i
  }
  return [...groups.entries()].sort((a, b) => rank(a[0]) - rank(b[0]))
}
