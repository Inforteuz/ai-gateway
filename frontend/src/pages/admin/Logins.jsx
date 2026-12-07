import { translateText as tr, useLang as useLocaleRefresh } from '../../i18n/index.jsx'
import { useEffect, useState } from 'react'
import { api, qs } from '../../api.js'
import { Empty, ErrorNote, Loading, useToast } from '../../components/ui.jsx'
import { fmtAgo, fmtDateTime } from '../../format.js'

// login_guard.RESULTS on the server
const RESULT = {
  ok: ['Kirdi', 'tag--ok'],
  bad_password: ['Parol noto‘g‘ri', 'tag--bad'],
  no_account: ['Bunday hisob yo‘q', 'tag--bad'],
  blocked: ['Hisob bloklangan', 'tag--bad'],
  code_sent: ['Emailga kod yuborildi', ''],
  totp_asked: ['Ilova kodi so‘raldi', ''],
  bad_code: ['Kod noto‘g‘ri', 'tag--bad'],
  code_expired: ['Kod bilan kira olmadi', 'tag--bad'],
  mail_failed: ['Kod yuborilmadi', 'tag--warn'],
  totp_on: ['2FA yoqildi', 'tag--ok'],
  totp_off: ['2FA o‘chirildi', 'tag--warn'],
}
const METHOD = { password: 'Parol', google: 'Google', telegram: 'Telegram', settings: 'Profil' }

/** Sign-in history rows; `compact` drops the user column (inside one user's card). */
export function LoginRows({ items, compact = false }) {
  useLocaleRefresh()
  return (
    <div className="table-wrap"><table className={`table logins ${compact ? 'logins--compact' : ''}`}>
      <thead><tr>
        <th>{tr('Vaqt')}</th>
        {!compact && <th>{tr('Foydalanuvchi')}</th>}
        <th>{tr('IP va joy')}</th>
        <th>{tr('Qurilma va usul')}</th>
        <th>{tr('Natija')}</th>
      </tr></thead>
      <tbody>
        {items.map((r) => {
          const [label, tone] = RESULT[r.result] || [r.result, '']
          return (
            <tr key={r.id}>
              <td className="nowrap logins__time" title={fmtDateTime(r.at)}>{fmtDateTime(r.at)}<div className="dim small">{fmtAgo(r.at)}</div></td>
              {!compact && <td className="logins__who"><b>{r.name || r.email || '-'}</b>{r.name && <div className="dim small">{r.email}</div>}</td>}
              <td className="nowrap logins__ip"><code>{r.ip || '-'}</code>{r.place && <div className="dim small">{r.place === 'local network' ? tr('Ichki tarmoq') : r.place}</div>}</td>
              <td className="logins__ua" title={r.user_agent}>
                {r.device || <span className="dim">{tr('Noma’lum')}</span>}
                <div className="dim small">{tr(METHOD[r.method] || r.method)}</div>
              </td>
              <td className="logins__res"><span className={`tag ${tone}`}>{tr(label)}</span></td>
            </tr>
          )
        })}
      </tbody>
    </table></div>
  )
}

export default function Logins() {
  useLocaleRefresh()
  const toast = useToast()
  const [q, setQ] = useState('')
  const [dq, setDq] = useState('')
  const [failed, setFailed] = useState(false)
  const [items, setItems] = useState(null)
  const [next, setNext] = useState(null)
  const [error, setError] = useState(null)
  const [more, setMore] = useState(false)
  useEffect(() => { const t = setTimeout(() => setDq(q.trim()), 250); return () => clearTimeout(t) }, [q])

  const load = () => {
    setError(null)
    return api.get('/portal/admin/logins' + qs({ q: dq, failed: failed ? 1 : '' }))
      .then((r) => { setItems(r.items); setNext(r.next) }).catch(setError)
  }
  useEffect(() => { setItems(null); load() }, [dq, failed])  // eslint-disable-line react-hooks/exhaustive-deps

  const loadMore = async () => {
    setMore(true)
    try {
      const r = await api.get('/portal/admin/logins' + qs({ q: dq, failed: failed ? 1 : '', before: next }))
      setItems((xs) => [...xs, ...r.items]); setNext(r.next)
    } catch (err) { toast(err, 'error') } finally { setMore(false) }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{tr('Kirish tarixi')}</h1>
          <p>{tr('Kim, qachon, qaysi IP va qurilmadan kirgani yoki kira olmagani. Yozuvlar bir yil saqlanadi.')}</p>
        </div>
      </div>
      <div className="hstack" style={{ gap: 10, marginBottom: 18, flexWrap: 'wrap' }}>
        <input className="input" style={{ maxWidth: 340 }} placeholder={tr('Email yoki IP bo‘yicha qidirish')} value={q}
               onChange={(e) => setQ(e.target.value)} aria-label={tr('Qidirish')} />
        <button type="button" className={`btn btn--small ${failed ? 'btn--primary' : ''}`} aria-pressed={failed}
                onClick={() => setFailed(!failed)}>{tr('Faqat muvaffaqiyatsizlar')}</button>
      </div>
      <ErrorNote error={error} retry={load} />
      {!items && !error && <Loading rows={6} />}
      {items && items.length === 0 && <Empty title={tr('Yozuv yo‘q')}>{tr(dq || failed ? 'Boshqa so‘z bilan qidirib ko‘ring.' : 'Kirishlar shu yerda paydo bo‘ladi.')}</Empty>}
      {items && items.length > 0 && (
        <div className="panel">
          <LoginRows items={items} />
          {next && <div className="logins__more"><button type="button" className="btn btn--small" disabled={more} onClick={loadMore}>{tr('Yana ko‘rsatish')}</button></div>}
        </div>
      )}
    </>
  )
}
