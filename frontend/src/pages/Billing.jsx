import { translateText as tr, useLang as useLocaleRefresh, getCurrency, getUsdRate } from '../i18n/index.jsx'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import FreeQuota from '../components/FreeQuota.jsx'
import { rolling } from '../components/Rolling.jsx'
import { useAuth } from '../auth.js'
import { Empty, ErrorNote, Loading, PageHead, Pager, useLoad } from '../components/ui.jsx'
import {
  IconPlus, IconSend,
} from '../components/icons.jsx'
import { fmtDateTime, fmtNumber, fmtSom, moneyUnit, ledgerNote } from '../format.js'

const KIND = { topup: 'To\'ldirish', usage: 'So\'rov', adjustment: 'Tuzatish', refund: 'Qaytarish', bonus: 'Sovg\'a', referral: 'Taklif mukofoti' }
const STATUS = { pending: ['Kutilmoqda', 'tag--warn'], approved: ['Tasdiqlandi', 'tag--ok'], rejected: ['Rad etildi', 'tag--bad'] }
const LIMIT = 20

export default function Billing() {
  useLocaleRefresh()
  const { freeMode } = useAuth()
  const sum = useLoad(() => api.get('/portal/account/summary'), [], { refreshMs: 15_000 })
  const topups = useLoad(() => api.get('/portal/topups'), [], { refreshMs: 15_000 })
  const [offset, setOffset] = useState(0)
  const ledger = useLoad(() => api.get(`/portal/ledger?limit=${LIMIT}&offset=${offset}`), [offset], { refreshMs: 15_000 })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const s = sum.data
  const last = topups.data?.items?.[0]

  // The link is made on click (a one-time token for an account without Telegram yet). The tab is
  // opened before the request, inside the click, so popup blockers let it through.
  const openBot = async () => {
    setBusy(true); setError('')
    const tab = window.open('', '_blank')
    try {
      const { url } = await api.post('/portal/topups/bot-link', {})
      if (tab) { tab.opener = null; tab.location.href = url } else window.location.assign(url)
    } catch (err) {
      if (tab) tab.close()
      setError(err.message)
    } finally { setBusy(false) }
  }

  if (freeMode) {
    return (
      <>
        <PageHead title={tr("Hisob")} lead={tr("Xizmat hozircha bepul.")} />
        <FreeQuota quota={s?.free_daily} style={{ marginBottom: 18 }} />
        <Empty title={tr("Xizmat hozircha bepul")}><span>{tr("Hamkorlar uchun pul yechilmaydi va hisobni to'ldirish shart emas. Har bir so'rovning tokenlarini")} <Link to="/app/usage">{tr("Sarf va cheklar")}</Link> {tr("bo'limida ko'rasiz.")}</span></Empty>
      </>
    )
  }

  return (
    <>
      <PageHead
        crumbs={<nav className="crumbs" aria-label={tr("Yo'l")}><Link to="/app">{tr("Bosh sahifa")}</Link><i>/</i><span>{tr("Hisob")}</span></nav>}
        title={tr("Hisob")}
        lead={tr("Hisobingizni to'ldiring va API xizmatlaridan foydalanishni davom ettiring.")}
      />
      <ErrorNote error={sum.error} retry={sum.reload} />
      {!s && !sum.error && <Loading rows={2} />}

      <div className="cols">
        <div className="vstack">
          {s && (
            <div className="balance-card">
              <div className="hstack" style={{ gap: 18, flexWrap: 'nowrap' }}>
                <div className="balance-big">
                  <span className="label">{tr("Joriy balansingiz")}</span>
                  <span className="figure">{rolling(fmtSom(s.balance, { unit: false }))}<small>{moneyUnit()}</small></span>
                  {s.held > 0 && <span className="note">{tr("Shundan")} {fmtSom(s.held)} {tr("hozir bajarilayotgan so'rovlar uchun band.")}</span>}
                  {getCurrency() === 'usd' && <span className="note">{tr("Hisob so'mda yuritiladi. Dollar faqat ko'rsatish uchun, Markaziy bank kursi bo'yicha: 1 $ = {v0} so'm.", { v0: fmtNumber(getUsdRate(), 2) })}</span>}
                </div>
              </div>
              <a className="btn btn--large" href="#toldirish"><IconPlus /> {tr("Hisobni to'ldirish")}</a>
            </div>
          )}
          <FreeQuota quota={s?.free_daily} />

          <section className="panel" id="toldirish">
            <div className="panel-head">
              <div className="panel-head__t" style={{ flex: 1 }}>
                <h2>{tr("Hisobni to'ldirish")}</h2>
                <p>{tr("To'lov faqat Telegram bot orqali qabul qilinadi.")}</p>
              </div>
            </div>

            <div className="steps-card">
              <div className="step-row">
                <span className="step-no">1</span>
                <div>
                  <b>{tr("Botni oching")}</b>
                  <p>{tr("Tugmani bosing: to'lov boti Telegram'da ochiladi va akkauntingizni taniydi.")}</p>
                </div>
              </div>
              <div className="step-row">
                <span className="step-no">2</span>
                <div>
                  <b>{tr("Summani tanlang")}</b>
                  <p>{tr("Botda «Hisobni to'ldirish» tugmasini bosing. Administrator to'lov ma'lumotini shu chatga yuboradi.")}</p>
                </div>
              </div>
              <div className="step-row">
                <span className="step-no">3</span>
                <div>
                  <b>{tr("Chekni botga yuboring")}</b>
                  <p>{tr("Tasdiqlangach balans avtomatik to'ldiriladi va bot sizga xabar beradi.")}</p>
                </div>
              </div>
            </div>

            <div className="paybot-cta">
              {error && <div className="alert alert--error" role="alert">{tr(error)}</div>}
              {s && !s.paybot?.enabled && <div className="alert" role="status">{tr("To'lov boti hozircha o'chirilgan. Yordam bo'limiga yozing.")} <Link to="/app/support">{tr("Yordam bo'limi")}</Link></div>}
              <button type="button" className="btn btn--primary btn--large" onClick={openBot} disabled={busy || !s?.paybot?.enabled}>
                <IconSend /> {tr(busy ? "Ochilmoqda…" : "Bot orqali to'lash")}
              </button>
              {s?.paybot?.enabled && <span className="hint">{s.paybot.linked
                ? tr("Telegram hisobingiz ulangan — bot sizni darhol taniydi.")
                : tr("Havola 15 daqiqa amal qiladi va Telegram hisobingizni shu akkauntga bog'laydi.")}</span>}
            </div>
          </section>
        </div>

        <aside className="panel aside-stack">
          <section className="aside-sec">
            <div className="panel-head">
              <div className="panel-head__t" style={{ flex: 1 }}>
                <h2>{tr("Doimiy online")}</h2>
                <p>{tr("Balansingiz yetarli bo'lsa, API so'rovlaringiz uzluksiz ishlaydi.")}</p>
              </div>
            </div>
          </section>

          <section className="aside-sec">
            <div className="panel-head">
              <div className="panel-head__t" style={{ flex: 1 }}><h2>{tr("So'nggi so'rov")}</h2></div>
            </div>
            {!last && <p className="muted small">{tr("Hali to'ldirish so'rovi yubormagansiz.")}</p>}
            {last && (
              <div className="mini-card">
                <span className="mini-card__label">{fmtDateTime(last.created_at)}</span>
                <div className="hstack" style={{ justifyContent: 'space-between' }}>
                  <b className="mini-card__fig">{fmtSom(last.amount)}</b>
                  <span className={`tag ${STATUS[last.status][1]}`}>{tr(STATUS[last.status][0])}</span>
                </div>
                {last.admin_note && <span className="dim small">{tr(last.admin_note)}</span>}
              </div>
            )}
          </section>

          <section className="aside-sec">
            <div className="panel-head">
              <div className="panel-head__t" style={{ flex: 1 }}><h2>{tr("Muhim ma'lumotlar")}</h2></div>
            </div>
            <div className="steps-list">
              <div className="step-row">
                <span className="step-no step-no--ok">1</span>
                <div><b>{tr("To'lov ma'lumotini faqat botdan oling.")}</b><p>{tr("Boshqa joydan kelgan rekvizitlarga qilingan to'lovlar hisobga olinmaydi.")}</p></div>
              </div>
              <div className="step-row">
                <span className="step-no step-no--ok">2</span>
                <div><b>{tr("To'lovdan so'ng chekni botga yuboring.")}</b><p>{tr("Chek rasmi yoki fayli administratorga yetkaziladi.")}</p></div>
              </div>
              <div className="step-row">
                <span className="step-no step-no--ok">3</span>
                <div><b>{tr("So'rov ko'rib chiqilgandan keyin balans to'ldiriladi.")}</b><p>{tr("Tasdiqlangandan so'ng balansingiz avtomatik ravishda yangilanadi.")}</p></div>
              </div>
            </div>
          </section>

          <section className="aside-sec aside-sec--help">
            <b>{tr("Savollaringiz bormi?")}</b>
            <p>{tr("To'lov bo'yicha savollarni botga yozing — administrator o'sha yerda javob beradi.")}</p>
            <Link to="/app/docs" className="btn btn--small"><IconSend /> {tr("Hujjatlarni ochish")}</Link>
          </section>
        </aside>
      </div>

      {/* div, not section: `.block:first-of-type` zeroes the top margin, and as a section it would be the first section on the page */}
      <div className="panel block">
        <div className="panel-head">
          <div className="panel-head__t"><h2>{tr("Hisob tarixi")}</h2><p>{tr("To'ldirish va so'rovlar bo'yicha barcha operatsiyalar.")}</p></div>
        </div>
        <ErrorNote error={ledger.error} retry={ledger.reload} />
        {ledger.data && ledger.data.items.length === 0 && <Empty title={tr("Hali operatsiya yo'q")}>{tr("To'ldirish va so'rovlar shu yerda ko'rinadi.")}</Empty>}
        {ledger.data && ledger.data.items.length > 0 && (
          <>
            <div className="table-wrap"><table className="table">
              <thead><tr><th>{tr("Sana")}</th><th>{tr("Tur")}</th><th>{tr("Izoh")}</th><th className="num">{tr("Summa")}</th><th className="num">{tr("Qoldiq")}</th></tr></thead>
              <tbody>
                {ledger.data.items.map((l) => (
                  <tr key={l.id}>
                    <td className="muted nowrap">{fmtDateTime(l.created_at)}</td>
                    <td><span className="tag">{tr(KIND[l.kind] || l.kind)}</span></td>
                    <td className="muted">{ledgerNote(l.note)}</td>
                    <td className="num"><b>{fmtSom(l.amount, { sign: true })}</b></td>
                    <td className="num muted">{fmtSom(l.balance_after)}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
            <Pager total={ledger.data.total} limit={LIMIT} offset={offset} onChange={setOffset} />
          </>
        )}
      </div>
    </>
  )
}
