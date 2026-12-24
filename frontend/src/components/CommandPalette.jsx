import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth, useSite } from '../auth.js'
import { fmtPrice } from '../format.js'
import { LANGS, getUsdRate, translateText as tr, useLang, useT } from '../i18n/index.jsx'
import { fadeOutCopy } from '../motion.js'
import { apiOrigin, isMediaModel } from '../site.js'
import { setTheme } from '../theme.js'
import { FamilyMark } from './Families.jsx'
import { mark, search } from './quickSearch.js'
import { useChooseCurrency, useToast } from './ui.jsx'
import { IconCoins, IconCopy, IconGlobe, IconLogout, IconMoon, IconPlus, IconSearch, IconSun, IconSunMoon, IconWallet } from './icons.jsx'

const MAC = typeof navigator !== 'undefined' && /mac|iphone|ipad/i.test(navigator.platform || navigator.userAgent)
export const SHORTCUT = MAC ? '⌘K' : 'Ctrl K'

/** Opens on ⌘K / Ctrl+K anywhere in the cabinet. */
export function useQuickSearch() {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    const onKey = (e) => {
      // e.code, not e.key: on a Russian layout the K key types "л"
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.code === 'KeyK') { e.preventDefault(); setOpen((v) => !v) }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])
  return [open, setOpen]
}

/** Quick search over the cabinet: pages, models and the actions people look for in menus. */
export default function CommandPalette({ nav, onClose }) {
  const t = useT()
  const go = useNavigate()
  const toast = useToast()
  const site = useSite()
  const { user, freeMode, logout } = useAuth()
  const { lang, setLang, currency } = useLang()
  const chooseCurrency = useChooseCurrency()
  const [query, setQuery] = useState('')
  const [at, setAt] = useState(0)
  const [models, setModels] = useState([])
  const [box, setBox] = useState(null)      // where the highlight sits: {top, height}
  const rootRef = useRef(null)
  const inputRef = useRef(null)
  const listRef = useRef(null)

  useEffect(() => {
    let alive = true
    api.get('/portal/models').then((r) => { if (alive) setModels(r.items || []) }).catch(() => { /* pages and actions still work */ })
    return () => { alive = false }
  }, [])

  // Focus goes in on opening and back to where it was on closing
  useLayoutEffect(() => {
    const node = rootRef.current
    const back = document.activeElement
    const host = node.closest('.console') || document.body
    inputRef.current.focus()
    return () => queueMicrotask(() => {
      if (node.isConnected) return
      fadeOutCopy(node, host)
      if (back?.isConnected && document.activeElement === document.body) back.focus({ preventScroll: true })
    })
  }, [])

  const groups = useMemo(() => {
    const actions = [
      { id: 'new-key', Icon: IconPlus, label: t('keys.new'), words: 'create yaratish создать kalit key', run: () => go('/app/keys?new=1') },
      !freeMode && { id: 'top-up', Icon: IconWallet, label: t('dash.topUp'), words: 'topup balans pul пополнить payment', run: () => go('/app/billing') },
      { id: 'base-url', Icon: IconCopy, label: tr('API manzilini nusxalash'), hint: `${apiOrigin(site)}/v1`, words: 'base_url endpoint copy копировать',
        run: () => navigator.clipboard.writeText(`${apiOrigin(site)}/v1`).then(() => toast(() => t('common.copied')), () => go('/app/docs')) },
      ...[['light', IconSun], ['dark', IconMoon], ['auto', IconSunMoon]].map(([mode, Icon]) => ({
        id: `theme-${mode}`, Icon, label: tr('Mavzu: {v0}', { v0: t(`theme.${mode}`) }), words: `theme mavzu tema rang тема ${mode}`, keep: true,
        run: () => setTheme(mode, { currentTarget: inputRef.current }),
      })),
      ...LANGS.filter((l) => l !== lang).map((l) => ({
        id: `lang-${l}`, Icon: IconGlobe, label: tr('Til: {v0}', { v0: t(`lang.name.${l}`) }), words: `language til язык ${l}`, keep: true, run: () => setLang(l),
      })),
      getUsdRate() > 0 && !freeMode && {
        id: 'currency', Icon: IconCoins, label: currency === 'usd' ? tr("Narxlarni so'mda ko'rsatish") : tr("Narxlarni dollarda ko'rsatish"),
        words: 'currency valyuta валюта usd uzs dollar som', keep: true, run: () => chooseCurrency(currency === 'usd' ? 'uzs' : 'usd'),
      },
      { id: 'logout', Icon: IconLogout, label: t('shell.logout'), words: 'logout sign out выйти', run: async () => { await logout(); go('/') } },
    ].filter(Boolean)
    const pages = nav.flatMap((g) => g.items.map((i) => ({ id: i.to, Icon: i.Icon, label: i.label, hint: g.title, words: i.words, run: () => go(i.to) })))
    return [
      { key: 'pages', title: tr('Sahifalar'), items: pages },
      { key: 'models', title: tr('Modellar'), onlyWhenTyping: true, items: models.map((m) => ({
        id: `model-${m.id}`, family: m.family, label: m.display_name || m.id, hint: m.id, words: `model ${m.family || ''}`,
        price: freeMode || isMediaModel(m) || !m.price_out_per_1m ? null : `${fmtPrice(m.price_in_per_1m)} / ${fmtPrice(m.price_out_per_1m)}`,
        run: () => go(`/app/catalog/${m.id}`),
      })) },
      { key: 'actions', title: tr('Amallar'), items: actions },
    ]
    // user: the menu differs by role
  }, [nav, models, t, lang, currency, freeMode, site, user, go, toast, setLang, chooseCurrency, logout])

  const shown = useMemo(() => search(groups, query), [groups, query])
  const flat = shown.flatMap((g) => g.items)
  const active = Math.min(at, flat.length - 1)
  const activeId = flat[active]?.id

  // The highlight is one element that slides from row to row
  useLayoutEffect(() => {
    const row = listRef.current?.querySelector('[aria-selected="true"]')
    setBox(row ? { top: row.offsetTop, height: row.offsetHeight } : null)
    row?.scrollIntoView({ block: 'nearest' })
  }, [activeId, shown])

  const pick = (item) => {
    if (!item) return
    if (!item.keep) onClose()
    item.run()
  }
  const onKey = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose() }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const step = e.key === 'ArrowDown' ? 1 : -1
      if (flat.length) setAt((active + step + flat.length) % flat.length)
    } else if (e.key === 'Enter') { e.preventDefault(); pick(flat[active]) }
    else if (e.key === 'Tab') e.preventDefault()   // the list is reached with the arrows
  }

  let index = -1
  return (
    <div ref={rootRef} className="overlay overlay--qs" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="qs" role="dialog" aria-modal="true" aria-label={tr('Tezkor qidiruv')} onKeyDown={onKey}>
        <div className="qs-field">
          <IconSearch />
          <input ref={inputRef} type="text" value={query} onChange={(e) => { setQuery(e.target.value); setAt(0) }}
            placeholder={tr('Sahifa, model yoki amal')} autoComplete="off" spellCheck="false"
            role="combobox" aria-expanded="true" aria-controls="qs-list" aria-autocomplete="list"
            aria-activedescendant={activeId ? `qs-${active}` : undefined} aria-label={tr('Tezkor qidiruv')} />
          <button type="button" className="qs-esc" onClick={onClose} aria-label={tr('Yopish')}>Esc</button>
        </div>
        <div className="qs-list" id="qs-list" role="listbox" aria-label={tr('Tezkor qidiruv')} ref={listRef}>
          {box && <span className="qs-marker" aria-hidden="true" style={{ height: box.height, transform: `translateY(${box.top}px)` }} />}
          {shown.map((g) => (
            <div key={g.key} role="group" aria-label={g.title}>
              <div className="qs-title" aria-hidden="true">{g.title}</div>
              {g.items.map((item) => {
                index += 1
                const i = index
                const [before, hit, after] = mark(item.label, query)
                return (
                  <div key={item.id} id={`qs-${i}`} role="option" aria-selected={i === active} className="qs-row"
                    onMouseMove={() => { if (i !== active) setAt(i) }} onClick={() => pick(item)}>
                    {item.Icon ? <item.Icon /> : <FamilyMark family={item.family} small />}
                    <span className="qs-row__label">{before}{hit && <mark>{hit}</mark>}{after}</span>
                    {item.hint && <span className="qs-row__hint">{item.hint}</span>}
                    {item.price && <span className="qs-row__price">{item.price}</span>}
                  </div>
                )
              })}
            </div>
          ))}
          {!flat.length && <p className="qs-none">{tr('Hech narsa topilmadi. Boshqa so‘z bilan urinib ko‘ring.')}</p>}
        </div>
        <div className="qs-foot" aria-hidden="true">
          <span><kbd>↑</kbd><kbd>↓</kbd> {tr('tanlash')}</span>
          <span><kbd>↵</kbd> {tr('ochish')}</span>
        </div>
      </div>
    </div>
  )
}
