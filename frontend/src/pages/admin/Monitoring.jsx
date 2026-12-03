import { translateText as tr, useLang as useLocaleRefresh, useT } from '../../i18n/index.jsx'
import { useEffect, useState } from 'react'
import { api, qs } from '../../api.js'
import Timeline from '../../components/Timeline.jsx'
import { Empty, ErrorNote, Loading, Pager, useLoad } from '../../components/ui.jsx'
import { fmtAgo, fmtDateTime, fmtDuration, fmtInt, fmtPct } from '../../format.js'

const LIMIT = 15

// Tier 3 (OR) accounts and our traffic to it. Short labels only (no architecture names in the UI).
const OR_STATE = { up: ['tag--ok', 'ishlayapti'], limited: ['tag--warn', 'limitda'], failing: ['tag--bad', 'xato'], off: ['', "o'chiq"] }
const OR_REASON = { balance: 'Taqsimlash', capacity: "Bo'sh tab yo'q", upstream_failure: "Xato o'rnida", provider_capacity: 'Navbat' }
function OrStatus() {
  const { data, error, reload } = useLoad(() => api.get('/portal/admin/or-status'), [], { refreshMs: 30_000 })
  const t = data?.traffic
  return (
    <section className="panel" style={{ marginBottom: 18 }}>
      <div className="panel-head"><h2>Tier 3 · OR</h2>
        {t && <span className="dim small">{tr("24 soat")}: {fmtInt(t.requests)} {tr("so'rov")}{t.requests ? ` · ${fmtPct((100 * t.ok) / t.requests)} OK · ${(t.avg_ms / 1000).toFixed(1)} s` : ''}</span>}
      </div>
      <ErrorNote error={error} retry={reload} />
      {!data && !error && <Loading rows={2} />}
      {t && Object.keys(t.by_reason).length > 0 && (
        <p className="dim small" style={{ marginBottom: 10 }}>
          {Object.entries(t.by_reason).map(([k, v]) => `${tr(OR_REASON[k] || k)}: ${fmtInt(v.requests)}`).join(' · ')}
        </p>
      )}
      {data && !data.configured && <p className="muted small">{tr("OR sozlanmagan.")}</p>}
      {data?.configured && !data.manage_key_set && (
        <p className="muted small">{tr("Akkauntlar holatini ko'rish uchun Sozlamalar → OR bo'limiga boshqaruv kalitini kiriting.")}</p>
      )}
      {data?.error && <p className="pg-error" role="alert">OR: {tr(data.error)}</p>}
      {data?.providers?.length > 0 && (
        <div className="table-wrap"><table className="table">
          <thead><tr><th>{tr("Manba")}</th><th>{tr("Akkaunt")}</th><th>{tr("Holat")}</th><th>{tr("Oxirgi xato")}</th></tr></thead>
          <tbody>{data.providers.map((p) => {
            const [cls, label] = OR_STATE[p.state] || OR_STATE.off
            return (
              <tr key={p.provider}>
                <td><code>{p.provider}</code></td>
                <td>{p.active}/{p.accounts}{p.limited > 0 && <span className="dim small"> · {p.limited} {tr("limitda")}</span>}</td>
                <td><span className={`tag ${cls}`}>{tr(label)}</span></td>
                <td className="dim small">{p.last_error ? <>{p.last_error} <span className="dim">({fmtAgo(p.last_error_at)})</span></> : '—'}</td>
              </tr>
            )
          })}</tbody>
        </table></div>
      )}
    </section>
  )
}

function ToolHealth() {
  const { data, error, reload } = useLoad(() => api.get('/portal/admin/cluster/metrics'), [], { refreshMs: 30_000 })
  const rows = data?.per_model || []
  return <section className="panel block">
    <div className="panel-head"><h2>{tr('Vosita protokoli')}</h2></div>
    <p className="hint">{tr('BK ishga tushganidan beri. Kesh javoblari model tezligidan alohida hisoblanadi.')}</p>
    <ErrorNote error={error} retry={reload} />
    {data && <div className="table-wrap"><table className="table">
      <thead><tr>{['Model', 'So‘rovlar', 'Qayta so‘rashlar', 'Chaqiruv tiklandi', 'Yakuniy javob', 'Chaqiruv qaytmadi', 'Qayta so‘rov p95', 'Javob keshi'].map(label => <th key={label}>{tr(label)}</th>)}</tr></thead>
      <tbody>{rows.map(row => <tr key={row.model}>
        <td><code>{row.model}</code></td><td>{fmtInt(row.tool_protocol?.requests || 0)}</td>
        <td>{fmtInt(row.tool_protocol?.retries || 0)}</td><td>{fmtInt(row.tool_protocol?.recovered || 0)}</td>
        <td>{fmtInt(row.tool_protocol?.final_answers || 0)}</td>
        <td>{fmtInt(row.tool_protocol?.missing_calls || 0)}</td><td>{fmtInt(row.tool_protocol?.retry_ms_p95 || 0)} ms</td>
        <td>{fmtInt(row.cache_hits || 0)}</td>
      </tr>)}</tbody>
    </table></div>}
  </section>
}

function RouteLatency({ rows }) {
  const t = useT()
  const millis = (ms) => ms == null ? '—' : `${fmtInt(ms)} ms`
  if (!rows?.length) return null
  return <section className="panel block">
    <div className="panel-head"><h2>{t('latency.routes')}</h2></div>
    <div className="table-wrap"><table className="table">
      <thead><tr>{['model', 'route', 'client', 'sample', 'queue', 'first', 'total', 'fallbacks'].map(key =>
        <th key={key}>{t(`latency.${key}`)}</th>)}</tr></thead>
      <tbody>{rows.map(r => <tr key={JSON.stringify([r.model, r.route, r.client])}>
        <td><code>{r.model}</code></td><td><code>{r.route}</code></td><td>{r.client}</td>
        <td className="num">{fmtInt(r.requests)}</td><td className="num nowrap">{millis(r.queue_p95)}</td>
        <td className="num nowrap">{millis(r.first_output_p95)}{r.first_output_samples > 0 && <small> · {fmtInt(r.first_output_samples)}</small>}</td>
        <td className="num nowrap">{millis(r.total_p95)}</td><td className="num">{fmtInt(r.fallbacks)}</td>
      </tr>)}</tbody>
    </table></div>
  </section>
}


function Failures({ days }) {
  useLocaleRefresh()
  const [category, setCategory] = useState('all')
  const [offset, setOffset] = useState(0)
  const { data, error, reload } = useLoad(() => api.get('/portal/admin/failures' + qs({ category, days, limit: LIMIT, offset })), [category, days, offset])
  useEffect(() => { setOffset(0) }, [category, days])
  const all = data ? data.counts.reduce((s, c) => s + c.count, 0) : 0
  return (
    <div className="block panel">
      <div className="panel-head">
        <h2>{tr("Bajarilmagan so'rovlar")}</h2>
        <span style={{ display: 'flex', gap: 8 }}>
          <a className="btn btn--small" href={`/portal/admin/reports/usage.csv?days=${days}&only_failed=true`}>{tr("CSV: xatolar")}</a>
          <a className="btn btn--small" href={`/portal/admin/reports/usage.csv?days=${days}`}>{tr("CSV: barcha so'rovlar")}</a>
        </span>
      </div>
      <div className="chips" role="group" aria-label={tr("Toifa")}>
        <button className={`chip ${category === 'all' ? 'is-on' : ''}`} onClick={() => setCategory('all')}>{tr("Hammasi")}<b>{tr(all)}</b></button>
        {data?.counts.map((c) => <button key={c.category} className={`chip ${category === c.category ? 'is-on' : ''}`} onClick={() => setCategory(c.category)}>{tr(c.label)}<b>{tr(c.count)}</b></button>)}
      </div>
      <ErrorNote error={error} retry={reload} />
      {!data && !error && <Loading rows={3} />}
      {data && data.items.length === 0 && <Empty title={tr("Bu davrda bajarilmagan so'rov yo'q")}>{tr("Tanlangan toifada xato topilmadi.")}</Empty>}
      {data && data.items.length > 0 && (
        <>
          <div className="table-wrap" style={{ marginTop: 10 }}><table className="table">
            <thead><tr><th>{tr("Vaqt")}</th><th>{tr("Foydalanuvchi")}</th><th>{tr("Sabab")}</th><th>HTTP</th><th>{tr("So'rov ID")}</th></tr></thead>
            <tbody>
              {data.items.map((f) => (
                <tr key={f.id}>
                  <td className="muted nowrap">{fmtDateTime(f.created_at)}</td>
                  <td>{tr(f.email || '-')}{f.key_name && <div className="dim small">{tr(f.key_name)}</div>}</td>
                  <td>{tr(f.reason)}<div className="dim small">{tr(f.category_label)}{tr(f.model !== '-' ? `, ${f.model}` : '')}</div></td>
                  <td><span className={`tag ${f.category === 'platform' ? 'tag--bad' : ''}`}>{tr(f.status_code)}</span></td>
                  <td><code className="dim">{f.request_id}</code></td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <Pager total={data.total} limit={LIMIT} offset={offset} onChange={setOffset} />
        </>
      )}
    </div>
  )
}

export default function Monitoring() {
  useLocaleRefresh()
  const [days, setDays] = useState(7)
  const { data: d, error, reload } = useLoad(() => api.get(`/portal/admin/monitoring?days=${days}`), [days], { refreshMs: 20_000 })
  const s = d?.status
  const q = d?.quality
  const maxCat = q ? Math.max(...q.by_category.map((c) => c.count), 1) : 1

  return (
    <>
      <div className="page-head">
        <div><h1>{tr("Monitoring")}</h1><p>{tr("Tierlar holati, uzilishlar hamda bajarilmagan so'rovlar. Sahifa 20 soniyada yangilanadi.")}</p></div>
        <div className="seg" role="group" aria-label={tr("Davr")}>
          {[[1, tr("24 soat")], [7, tr("7 kun")], [30, tr("30 kun")]].map(([n, l]) => <button key={n} className={days === n ? 'is-on' : ''} onClick={() => setDays(n)}>{tr(l)}</button>)}
        </div>
      </div>
      <ErrorNote error={error} retry={reload} />
      {!d && !error && <Loading rows={4} />}
      {d && (
        <>
          {!d.monitor_enabled && <div className="alert alert--warn" style={{ marginBottom: 18 }}>{tr("Fon monitoringi o'chirilgan (SF_MONITOR=0): tarix yozilmaydi.")}</div>}
          <div className="panel" style={{ marginBottom: 20 }}>
            <div className="big-state">
              <span className={`dot ${s.online ? 'dot--on' : 'dot--off'}`} />
              <b>{tr(s.label)}</b>
              {s.since && <span className="muted">{tr("{v0}dan beri", { v0: fmtDuration(Date.now() / 1000 - s.since) })}</span>}
            </div>
            {s.error && !s.online && <p className="dim small" style={{ marginTop: 10 }}>{tr("Tekshiruv xabari:")} {tr(s.error)}</p>}
          </div>
          <div className="metric-grid">
            <div className="metric"><span className="label">{tr("24 soat")}</span><b>{fmtPct(d.uptime.h24)}</b><span className="trend up">{tr("uptime")}</span></div>
            <div className="metric"><span className="label">{tr("7 kun")}</span><b>{fmtPct(d.uptime.d7)}</b><span className="trend">{tr("uptime")}</span></div>
            <div className="metric"><span className="label">{tr("30 kun")}</span><b>{fmtPct(d.uptime.d30)}</b><span className="trend">{tr("uptime")}</span></div>
            <div className="metric"><span className="label">{tr("Tekshiruv")}</span><b>{tr(s.latency_ms != null ? `${s.latency_ms}` : '-')}<small>{tr("ms")}</small></b><span className="trend">{tr(s.last_check ? fmtAgo(s.last_check) : '-')}</span></div>
            <div className="metric"><span className="label">{tr("Hozirgi so'rovlar")}</span><b>{tr(s.in_flight)}<small> / {tr(s.queued)}</small></b><span className="trend">{tr("bajarilmoqda / navbatda")}</span></div>
          </div>

          {s.providers && <section className="panel block">
            <div className="panel-head"><h2>{tr("Taqsimot")}</h2><span className="dim small">{tr("Faol / navbatda")}</span></div>
            <div className="metric-grid">{Object.entries(s.providers).map(([provider, counts]) =>
              <div key={provider} className="metric"><span className="label">{tr(({ local: "Mahalliy modellar", cluster: "BK", external: "Tashqi API" })[provider] || provider)}</span>
                <b>{counts.active}<small> / {counts.queued}</small></b></div>)}</div>
          </section>}
          <div className="block panel">
            <div className="panel-head"><h2>{tr("Oxirgi 24 soat")}</h2></div>
            <Timeline items={d.timeline} />
          </div>

          <div className="block panel">
            <div className="panel-head"><h2>{tr("Uzilishlar")}</h2></div>
            {d.incidents.length === 0
              ? <Empty title={tr("Uzilish bo'lmagan")}>{tr("Model serveri uzilmasdan ishlagan. Birinchi uzilish shu yerda yoziladi.")}</Empty>
              : (
                <div className="table-wrap"><table className="table">
                  <thead><tr><th>{tr("Boshlandi")}</th><th>{tr("Tugadi")}</th><th>{tr("Davomiyligi")}</th><th>{tr("Sabab")}</th><th className="num">{tr("Bajarilmagan so'rov")}</th><th className="num">{tr("Foydalanuvchi")}</th></tr></thead>
                  <tbody>
                    {d.incidents.map((i) => (
                      <tr key={i.id}>
                        <td className="nowrap">{fmtDateTime(i.started_at)}</td>
                        <td className="nowrap">{tr(i.ongoing ? <span className="tag tag--bad">{tr("davom etmoqda")}</span> : fmtDateTime(i.ended_at))}</td>
                        <td className="nowrap"><b>{fmtDuration(i.duration)}</b></td>
                        <td>{tr(i.reason_text)}</td>
                        <td className="num"><b>{fmtInt(i.failed_requests)}</b></td>
                        <td className="num muted">{fmtInt(i.affected_users)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table></div>
              )}
          </div>

          <div className="cols block">
            <section className="panel">
              <div className="panel-head"><h2>{tr("So'rovlar sifati")}</h2></div>
              <div className="metric-grid">
                <div className="metric"><span className="label">{tr("So'rovlar")}</span><b>{fmtInt(q.requests)}</b></div>
                <div className="metric"><span className="label">{tr("Muvaffaqiyat")}</span><b>{fmtPct(q.success_rate)}</b></div>
                <div className="metric"><span className="label">{tr("Ishonchlilik")}</span><b>{fmtPct(q.reliability)}</b></div>
                <div className="metric"><span className="label">{tr("Javob (o'rta)")}</span><b>{tr(q.latency_p50 != null ? `${(q.latency_p50 / 1000).toFixed(1)}` : '-')}<small>{tr("s")}</small></b></div>
                <div className="metric"><span className="label">{tr("Javob (95%)")}</span><b>{tr(q.latency_p95 != null ? `${(q.latency_p95 / 1000).toFixed(1)}` : '-')}<small>{tr("s")}</small></b></div>
                <div className="metric"><span className="label">TTFB</span><b>{tr(q.ttfb_p50 != null ? `${(q.ttfb_p50 / 1000).toFixed(1)}` : '-')}<small>{tr("s")}</small></b></div>
              </div>
              <p className="hint" style={{ marginTop: 14 }}>{tr("\"Ishonchlilik\": faqat model yoki serverga bog'liq xatolar. Hisob yetmaganlik, chegara va noto'g'ri so'rovlar kirmaydi.")}</p>
            </section>
            <section className="panel">
              <div className="panel-head"><h2>{tr("Xatolar toifalari")}</h2></div>
              {tr(q.failed === 0 ? <p className="muted">{tr("Bu davrda xato bo'lmagan.")}</p> : q.by_category.map((c) => (
                <div className="hbar" key={c.category}>
                  <span>{tr(c.label)}</span>
                  <span className="track"><span className={`fill ${c.category === 'platform' ? 'fill--bad' : ''}`} style={{ width: `${(c.count / maxCat) * 100}%` }} /></span>
                  <b className="num">{fmtInt(c.count)}</b>
                </div>
              )))}
            </section>
          </div>

          <RouteLatency rows={q.routes} />
          <p className="hint">{tr('Model tezligi: ma’lum kesh javoblari chiqarib tashlangan. Eski yozuvlarda kesh belgisi bo‘lmasligi mumkin.')}</p>
          <OrStatus />
          <ToolHealth />

          <Failures days={days} />
        </>
      )}
    </>
  )
}
