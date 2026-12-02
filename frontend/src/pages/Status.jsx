import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { useCallback, useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { Loading, useLoad } from '../components/ui.jsx'
import { IconClock } from '../components/icons.jsx'
import ChannelStatus from '../components/ChannelStatus.jsx'
import PelicanMonitor from '../components/PelicanMonitor.jsx'
import { fmtDateTime, fmtDay, fmtDuration, fmtPct, fmtTime } from '../format.js'

// The status page refreshes itself. While the page is hidden (another tab,
// minimized window) we send no requests, to spare the server and the client's
// battery. It refreshes once immediately when it becomes visible again.
const REFRESH_MS = 30_000
// Outage reasons come as codes (backend monitor.PUBLIC_REASON), so every language gets its own text.
const REASON_TEXT = { connection: 'Aloqa uzilgan', service: 'Model xizmati javob bermayapti' }

export default function Status({ inApp = false }) {
  useLocaleRefresh()
  const cur = useLoad(() => api.get('/portal/status'), [])
  const hist = useLoad(() => api.get('/portal/status/history'), [])
  const mods = useLoad(() => api.get('/portal/status/models'), [])
  const chan = useLoad(() => api.get('/portal/status/channels'), [])
  const pel = useLoad(() => api.get('/portal/status/pelican'), [])
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'pelican' ? 'pelican' : 'channels'
  const pickTab = (t) => setParams((p) => { const n = new URLSearchParams(p); if (t === 'channels') n.delete('tab'); else n.set('tab', t); return n }, { replace: true })
  const c = cur.data, h = hist.data, m = mods.data
  const [updatedAt, setUpdatedAt] = useState(null)

  const refresh = useCallback(() => { cur.reload(); hist.reload(); mods.reload(); chan.reload(); pel.reload() }, [cur.reload, hist.reload, mods.reload, chan.reload, pel.reload])

  useEffect(() => { if (c) setUpdatedAt(Date.now() / 1000) }, [c])

  useEffect(() => {
    const t = setInterval(() => {
      if (document.visibilityState === 'visible') refresh()
    }, REFRESH_MS)
    const onVisible = () => { if (document.visibilityState === 'visible') refresh() }
    document.addEventListener('visibilitychange', onVisible)
    return () => { clearInterval(t); document.removeEventListener('visibilitychange', onVisible) }
  }, [refresh])
  // Model states: down first, then unknown, then up.
  const STATE_ORDER = { down: 0, fallback: 1, unknown: 2, up: 3 }
  const models = [...(m?.items || [])].sort(
    (a, b) => (STATE_ORDER[a.state] ?? 3) - (STATE_ORDER[b.state] ?? 3) || a.model.localeCompare(b.model))
  // The heading agrees with the channel cards below: a model counts as down (or on its
  // reserve) if either the live state or its latest hourly check says so.
  const cards = (chan.data?.groups || []).flatMap((g) => g.items)
  const idsWhere = (live, card) => [...new Set([
    ...models.filter((x) => x.state === live).map((x) => x.model),
    ...cards.filter((x) => x.state === card).map((x) => x.id),
  ])]
  const downModels = idsWhere('down', 'down')
  const fallbackModels = idsWhere('fallback', 'degraded').filter((id) => !downModels.includes(id))
  const heading = !c
    ? tr("Tekshirilmoqda...")
    : downModels.length > 0
      ? tr("Ba'zi modellar ishlamayapti")
      : fallbackModels.length > 0
        ? tr("Ayrim modellar zaxira rejimida")
        : c.model_online ? tr("Hamma narsa ishlayapti") : tr("Model hozir ulanmagan")

  const cls = (d) => (d.uptime == null ? '' : d.uptime >= 99.5 ? 'is-ok' : d.uptime >= 95 ? 'is-warn' : 'is-bad')
  return (
    <div className={inApp ? 'status-page status-page--app' : 'wrap status-page'} style={{ paddingBottom: 64 }}>
      <section className="status-hero">
        <h1>{tr(heading)}</h1>
        {c && (
          <p className="muted" style={{ maxWidth: '38rem' }}>
            {tr(downModels.length > 0
              ? tr("{v0} ta model hozir javob bermayapti. Qolgan modellar odatdagidek ishlaydi; javob kelmagan so'rov uchun pul yechilmaydi.", { v0: (downModels.length) })
              : fallbackModels.length > 0
                ? tr("{v0} ta model zaxira orqali javob bermoqda: so'rovlar qabul qilinadi, javob biroz sekinroq bo'lishi mumkin.", { v0: (fallbackModels.length) })
                : c.model_online
                ? tr("Barcha modellar so'rovlarga javob bermoqda{v0}.", { v0: (c.since ? ', ' + tr("{v0}dan beri uzilishsiz", { v0: fmtDuration(Date.now() / 1000 - c.since) }) : '') })
                : tr("{v0}. So'rovlar qabul qilinmaydi va pul yechilmaydi. Ulanish tiklanishi bilan avtomatik ishlay boshlaydi.", { v0: (c.label) }))}
          </p>
        )}
        <div className="status-meta">
          <span className="date-pill">
            <IconClock />
            {tr(updatedAt ? tr("Yangilandi: {v0}", { v0: (fmtTime(updatedAt)) }) : 'Yangilanmoqda...')}
          </span>
          <span className="dim small">{tr("Har 30 soniyada o'zi yangilanadi.")}</span>
          <button className="btn btn--small" onClick={refresh} disabled={cur.loading}>
            {tr(cur.loading ? 'Yangilanmoqda...' : tr("Hozir yangilash"))}
          </button>
        </div>
      </section>
      <div className="status-tabs" role="tablist" aria-label={tr('Holat bo‘limlari')}>
        <button type="button" role="tab" id="tab-channels" aria-controls="panel-channels" aria-selected={tab === 'channels'} className={tab === 'channels' ? 'is-on' : ''} onClick={() => pickTab('channels')}>{tr('Kanal holati')}</button>
        <button type="button" role="tab" id="tab-pelican" aria-controls="panel-pelican" aria-selected={tab === 'pelican'} className={tab === 'pelican' ? 'is-on' : ''} onClick={() => pickTab('pelican')}>{tr('Pelican monitor')}</button>
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === 'channels' ? <ChannelStatus data={chan.data} /> : (pel.data ? <PelicanMonitor data={pel.data} /> : <Loading rows={3} />)}
      </div>

      {!h && <Loading rows={3} />}
      {h && (
        <>
          <div className="block-head" style={{ marginTop: 28 }}>
            <div className="panel-head__t">
              <h2>{tr("API xizmati ishonchliligi")}</h2>
              <p className="muted small"> {tr("Xizmat har daqiqada avtomatik tekshiriladi.")} {h.since_date && <> {tr("Hisob xizmat ishga tushgan kundan —")} {fmtDay(h.since_date)} {tr("dan boshlanadi.")}</>}
              </p>
            </div>
          </div>
          <div className="metric-grid">
            <div className="metric"><span className="label">{tr("24 soat")}</span><b>{fmtPct(h.uptime.h24)}</b><span className="trend up">{tr("uptime")}</span></div>
            <div className="metric"><span className="label">{tr("7 kun")}</span><b>{fmtPct(h.uptime.d7)}</b><span className="trend">{tr("uptime")}</span></div>
            <div className="metric"><span className="label">{tr("30 kun")}</span><b>{fmtPct(h.uptime.d30)}</b><span className="trend">{tr("uptime")}</span></div>
          </div>
          <div className="panel" style={{ marginTop: 24 }}>
            <div className="panel-head"><h2>{tr(h.daily.length < 30 ? tr("Ishga tushgandan beri") : tr("Oxirgi 30 kun"))}</h2></div>
            <div className="daybars" role="img" aria-label={tr("Kunlik ishlash foizi")}>
              {h.daily.map((d) => <span key={d.date} className={cls(d)} title={`${fmtDay(d.date)}: ${d.uptime == null ? tr("ma'lumot yo'q") : fmtPct(d.uptime)}${d.incidents ? tr(", {v0} ta uzilish", { v0: (d.incidents) }) : ''}`} />)}
            </div>
            <div className="legend">
              <span><i className="tl tl--up" /> {tr("99,5% dan yuqori")}</span>
              <span><i className="tl" style={{ background: 'var(--amber)' }} /> 95-99,5%</span>
              <span><i className="tl tl--tunnel_down" /> {tr("95% dan past")}</span>
              <span><i className="tl tl--none" /> {tr("Ma'lumot yo'q")}</span>
            </div>
          </div>
          <div className="panel" style={{ marginTop: 16 }}>
            <div className="panel-head"><h2>{tr("Uzilishlar")}</h2></div>
            {h.incidents.length === 0 ? <p className="muted">{tr(h.daily.length < 30 ? tr("Ishga tushgandan beri") : tr("So'nggi 30 kunda"))} {tr("uzilish bo'lmagan.")}</p> : (
              <div className="table-wrap"><table className="table">
                <thead><tr><th>{tr("Boshlandi")}</th><th>{tr("Davomiyligi")}</th><th>{tr("Sabab")}</th></tr></thead>
                <tbody>{h.incidents.map((i) => (
                  <tr key={i.started_at}><td className="nowrap">{fmtDateTime(i.started_at)}</td><td className="nowrap"><b>{fmtDuration(i.duration)}</b>{i.ongoing && <> <span className="tag tag--bad">{tr("davom etmoqda")}</span></>}</td><td className="muted">{tr(REASON_TEXT[i.reason] || i.reason_text || REASON_TEXT.connection)}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
