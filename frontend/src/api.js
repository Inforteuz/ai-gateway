// Portal API client. The session lives in a cookie; mutating requests carry a CSRF header.
import { translate, translateServerTemplate, translateText, getLang } from './i18n/index.jsx'

/** The server's Uzbek error text in the current language: by the text itself, by its shape when
 *  it carries values, then by the error code (backend/tests/test_error_i18n.py keeps them covered). */
function localize(code, message) {
  const translated = translateText(message)
  if (getLang() === 'uz' || translated !== message) return translated
  const filled = translateServerTemplate(code, message)
  if (filled != null) return filled
  const known = translate(`api.err.${code}`)
  return known !== `api.err.${code}` ? known : message
}

export class ApiError extends Error {
  /** `message` is the server's source text; `source` rebuilds a client-made message. */
  constructor(status, code, message, source) {
    super(source ? source() : localize(code, message))
    this.status = status
    this.code = code
    this.source = source || (() => localize(code, message))
  }

  /** The message in the language picked now, not the one picked when the request failed. */
  localized() { return this.source() }
}

async function request(method, path, body) {
  const headers = { Accept: 'application/json' }
  if (method !== 'GET') headers['X-SF-CSRF'] = '1'
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let res
  try {
    res = await fetch(path, { method, headers, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body) })
  } catch {
    throw new ApiError(0, 'network', null, () => translate('api.network'))
  }
  let data = null
  try { data = await res.json() } catch { /* empty body */ }
  if (!res.ok) {
    const e = data?.error
    const status = res.status
    throw new ApiError(status, e?.code || 'error', e?.message, e?.message ? undefined : () => translate('api.status', { status }))
  }
  return data
}

export const api = {
  get: (p) => request('GET', p),
  post: (p, b = {}) => request('POST', p, b),
  patch: (p, b = {}) => request('PATCH', p, b),
  put: (p, b = {}) => request('PUT', p, b),
  del: (p) => request('DELETE', p),
}

export const qs = (o) => {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== null && v !== '' && v !== false) p.set(k, v)
  const s = p.toString()
  return s ? `?${s}` : ''
}
