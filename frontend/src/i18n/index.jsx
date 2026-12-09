// Minimal i18n: flat dictionaries per language, `{name}` interpolation and a
// fallback chain (current language -> Uzbek -> the key itself).
//
// Language priority: the viewer's explicit choice (localStorage) -> the
// server default (`site.default_lang`) -> "uz".
import { createContext, Fragment, isValidElement, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import uz from './uz.js'
import uzExtra from './uz-extra.js'
import { fillTemplate } from './serverText.js'

const DICTS = { uz: { ...uzExtra, ...uz } }
const pending = {}
function loadLanguage(lang) {
  if (DICTS[lang]) return Promise.resolve()
  if (!pending[lang]) {
    const modules = lang === 'ru' ? [import('./ru.js'), import('./ru-extra.js')] : [import('./en.js'), import('./en-extra.js')]
    pending[lang] = Promise.all(modules).then(([main, extra]) => {
      DICTS[lang] = { ...extra.default, ...main.default }
    }).catch((error) => { delete pending[lang]; throw error })
  }
  return pending[lang]
}
/** Languages offered in the switcher (an unknown `default_lang` falls back to Uzbek). */
export const LANGS = ['uz', 'ru', 'en']
export const FALLBACK_LANG = 'uz'
const STORAGE_KEY = 'sf-lang'

const isSupported = (l) => LANGS.includes(l)

function readStored() {
  try {
    const v = window.localStorage.getItem(STORAGE_KEY)
    return isSupported(v) ? v : null
  } catch {
    return null // private mode or blocked storage
  }
}

function writeStored(lang) {
  try { window.localStorage.setItem(STORAGE_KEY, lang) } catch { /* private mode */ }
}

// Mirrors the provider's language for code outside React (formatters, API errors).
let current = readStored() || FALLBACK_LANG
export const getLang = () => current

function lookup(lang, key) {
  const own = DICTS[lang]?.[key]
  if (own != null) return own
  const fb = DICTS[FALLBACK_LANG][key]
  return fb != null ? fb : key
}

const norm = (text) => text.replace(/\s+/g, ' ').trim()
const reverse = {}
/**
 * The dictionary key a string shown in `lang` was made from, so a message built
 * earlier (a toast) can be shown again after the language changes. Null for text
 * that is not a whole dictionary entry: server data, sentences with values filled in.
 */
export function sourceKey(text, lang = current) {
  if (typeof text !== 'string' || !DICTS[lang]) return null
  let map = reverse[lang]
  if (!map) {
    map = new Map()
    // keys `lang` lacks fall back to Uzbek, so its values can appear in any language
    for (const dict of [DICTS[FALLBACK_LANG], DICTS[lang]]) {
      for (const [key, value] of Object.entries(dict)) if (typeof value === 'string') map.set(norm(value), key)
    }
    reverse[lang] = map
  }
  return map.get(norm(text)) ?? null
}

/**
 * Translates `key` for `lang`. Plain values in `vars` are interpolated into
 * the string; if any value is a React element, an array of nodes is returned
 * instead so links and markup can be embedded in a sentence.
 */
export function translate(key, vars, lang = current) {
  const template = String(lookup(lang, key))
  if (!vars) return template
  const rich = Object.values(vars).some((v) => isValidElement(v))
  if (!rich) {
    return template.replace(/\{(\w+)\}/g, (m, name) => (name in vars && vars[name] != null ? String(vars[name]) : m))
  }
  return template.split(/(\{\w+\})/g).filter(Boolean).map((part, i) => {
    const m = /^\{(\w+)\}$/.exec(part)
    const value = m && m[1] in vars ? vars[m[1]] : part
    return <Fragment key={i}>{value}</Fragment>
  })
}

/** Locale tag for Intl/Date APIs. */
const LOCALES = { uz: 'uz-UZ', ru: 'ru-RU', en: 'en-US' }
export const localeOf = (lang = current) => LOCALES[lang] || LOCALES[FALLBACK_LANG]

// Display currency. The balance, the ledger and every payment stay in so'm; dollars are a
// view only, converted at the day's Central Bank rate the server sends (`site.usd_rate`).
// Without a rate the switch is hidden and everything shows in so'm.
export const CURRENCIES = ['uzs', 'usd']
const CURRENCY_KEY = 'sf-currency'
function readCurrency() {
  try {
    const v = window.localStorage.getItem(CURRENCY_KEY)
    return CURRENCIES.includes(v) ? v : null
  } catch {
    return null
  }
}
// The same choice as a cookie, so a Google or Telegram sign-up (a redirect, or a signed widget
// result the page cannot add to) opens the new account in it (routes_auth.CURRENCY_COOKIE)
function writeCurrencyCookie(c) {
  try {
    const secure = window.location.protocol === 'https:' ? '; secure' : ''
    document.cookie = `sf_currency=${c}; path=/; max-age=31536000; samesite=lax${secure}`
  } catch { /* no document (tests) */ }
}
let currentCurrency = readCurrency() || 'uzs'
if (readCurrency()) writeCurrencyCookie(currentCurrency)   // a choice made before the cookie existed
let usdRate = 0
/** UZS per 1 USD, or 0 when the server has no rate yet. */
export const getUsdRate = () => usdRate
export function setUsdRate(rate) { usdRate = Number(rate) > 0 ? Number(rate) : 0 }
/** The currency formatters use: dollars only when chosen AND a rate is known. */
export const getCurrency = () => (currentCurrency === 'usd' && usdRate > 0 ? 'usd' : 'uzs')

const LangCtx = createContext({ lang: FALLBACK_LANG, setLang: () => {}, currency: 'uzs', setCurrency: () => {} })

export function LangProvider({ defaultLang, accountCurrency, children }) {
  const [chosen, setChosen] = useState(readStored)
  const [, setRevision] = useState(0)
  const [loadError, setLoadError] = useState(false)
  const wanted = chosen || (isSupported(defaultLang) ? defaultLang : FALLBACK_LANG)
  // While a language's dictionary downloads, the page stays in the last loaded one
  // instead of being swapped for a loader, which would drop open forms, dialogs and toasts.
  const shownRef = useRef(null)
  if (DICTS[wanted]) shownRef.current = wanted
  const lang = shownRef.current || wanted
  useEffect(() => {
    let alive = true
    setLoadError(false)
    loadLanguage(wanted).then(() => { if (alive) setRevision(n => n + 1) }).catch(() => {
      if (!alive) return
      const back = shownRef.current
      if (back && back !== wanted) { writeStored(back); setChosen(back) } else setLoadError(true)
    })
    return () => { alive = false }
  }, [wanted])
  // Set during render so formatters called by children already see the new language.
  current = lang

  useEffect(() => { document.documentElement.lang = lang }, [lang])

  const setLang = useCallback((l) => {
    if (!isSupported(l)) return
    writeStored(l)
    setChosen(l)
  }, [])

  // Kept in the language context so every component that refreshes on a language change
  // (useLang / useLocaleRefresh) also redraws its amounts on a currency change.
  const [currency, setCurrencyState] = useState(currentCurrency)
  const setCurrency = useCallback((c) => {
    if (!CURRENCIES.includes(c)) return
    currentCurrency = c
    try { window.localStorage.setItem(CURRENCY_KEY, c) } catch { /* private mode */ }
    writeCurrencyCookie(c)
    setCurrencyState(c)
  }, [])

  // The account's currency (picked at sign-up, changed in Profile) wins when the user signs in
  // or it changes on the server; the switch in the bar still changes it at any time.
  useEffect(() => { if (accountCurrency) setCurrency(accountCurrency) }, [accountCurrency, setCurrency])

  const value = useMemo(() => ({ lang, setLang, currency, setCurrency }), [lang, setLang, currency, setCurrency])
  if (!DICTS[lang]) return <div role="status" className="loading">{loadError
    ? <button className="btn" onClick={() => { setLoadError(false); loadLanguage(wanted).then(() => setRevision(n => n + 1)).catch(() => setLoadError(true)) }}>↻ Retry / Повторить / Qayta urinish</button>
    : '…'}</div>
  return <LangCtx.Provider value={value}>{children}</LangCtx.Provider>
}

export const useLang = () => useContext(LangCtx)

/** Returns `t(key, vars)` bound to the current language. */
export function useT() {
  const { lang } = useContext(LangCtx)
  return useCallback((key, vars) => translate(key, vars, lang), [lang])
}

/** Translate static/dynamic interface labels; preserve numbers, markup and unknown data. */
/**
 * A server error message with values in it, in the current language (`api.tpl.<code>` holds its
 * Uzbek shape, see serverText.js). Null when the code has no shape or the message does not fit it.
 */
export function translateServerTemplate(code, message) {
  const key = `api.tpl.${code}`
  const vars = fillTemplate(DICTS[FALLBACK_LANG][key], message)
  return vars ? translate(key, vars) : null
}

export function translateText(value, vars) {
  if (Array.isArray(value)) return value.map((item) => translateText(item, vars))
  if (typeof value !== 'string') return value
  const key = value.replace(/\s+/g, ' ').trim()
  if (!Object.hasOwn(DICTS[FALLBACK_LANG], key)) return value
  return translate(key, vars)
}


/** A model's description in the current language. Russian and English come from
 *  the admin (models.description_ru / _en); without one, the Uzbek text goes
 *  through the dictionary as before. */
export function modelDescription(m, lang = current) {
  if (!m) return ''
  const own = lang === 'ru' ? m.description_ru : lang === 'en' ? m.description_en : ''
  return own || translateText(m.description || '')
}
