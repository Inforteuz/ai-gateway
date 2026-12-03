import { translateText as tr, useT } from '../i18n/index.jsx'
import { fmtInt } from '../format.js'

// Admin also sees the load-sharing reasons; a client only "size" routes and "fallback" (backend filters)
const ROUTE_REASON = {
  input_size: 'Kontekst hajmi', tool_speed: 'Vosita tezligi', local_speed: 'Tezkor javob',
  provider_capacity: 'Provayder navbati', upstream_failure: 'Zaxira yo‘li', fallback: 'Zaxira yo‘li',
  balance: 'Taqsimlash', speed: 'Katta so‘rov', capacity: 'Bo‘sh tab yo‘q',
}

export default function RequestAttribution({ item, admin = false }) {
  const t = useT()
  const a = item.attribution || {}
  return <details className="request-details">
    <summary>{tr(a.client || tr('Noma’lum mijoz'))} · {tr(a.project || tr('Loyiha belgilanmagan'))}</summary>
    <dl className="kv">
      <dt>{tr('So‘rov ID')}</dt><dd><code>{item.request_id}</code></dd>
      <dt>{tr('API yo‘li')}</dt><dd><code>/v1/{item.endpoint}</code></dd>
      <dt>{tr('Maqsad')}</dt><dd>{tr(a.purpose || '—')}</dd>
      <dt>{tr('Chaqirilgan vositalar')}</dt><dd>{tr((a.called_tools || []).join(', ') || '—')}</dd>
      <dt>{tr('Taklif qilingan vositalar')}</dt><dd>{tr((a.requested_tools || []).join(', ') || '—')}</dd>
      <dt>{tr('Navbatda kutish')}</dt><dd>{tr(a.queue_ms == null ? '—' : `${a.queue_ms} ms`)}</dd>
      <dt>{t(a.first_output_ms == null ? 'promptCache.firstByte' : 'promptCache.firstOutput')}</dt>
      <dd>{(a.first_output_ms ?? item.ttfb_ms) == null ? '—' : `${fmtInt(a.first_output_ms ?? item.ttfb_ms)} ms`}</dd>
      {a.prompt_cache_read_tokens != null && <><dt>{t('promptCache.read')}</dt><dd>{fmtInt(a.prompt_cache_read_tokens)}</dd></>}
      {a.prompt_cache_write_tokens != null && <><dt>{t('promptCache.write')}</dt><dd>{fmtInt(a.prompt_cache_write_tokens)}</dd></>}
      {a.route_reason && (admin || a.route_model || a.route_reason === 'fallback') && <><dt>{tr('Javob bergan model')}</dt><dd>{a.route_model && <><code>{a.route_model}</code> · </>}{tr(ROUTE_REASON[a.route_reason] || a.route_reason)}</dd></>}
      {a.cache_hit != null && <><dt>{tr('Javob keshi')}</dt><dd>{tr(a.cache_hit ? 'Keshdan' : 'Yangi javob')}</dd></>}
      {a.tool_protocol && <><dt>{tr('Vosita qayta so‘rovi')}</dt><dd>{tr(a.tool_protocol.final_answer ? 'Yakuniy javob' : a.tool_protocol.retried ? (a.tool_protocol.recovered ? 'Chaqiruv tiklandi' : 'Chaqiruv qaytmadi') : 'Qayta so‘ralmagan')} · {a.tool_protocol.retry_ms || 0} ms</dd></>}
      {a.reasoning_tokens != null && <><dt>{tr('Fikrlash tokenlari')}</dt><dd>{a.reasoning_tokens}</dd></>}
      {admin && <><dt>{tr('Yo‘nalish')}</dt><dd>{item.tier || '—'} · {tr(a.route_model || item.model)}</dd></>}
    </dl>
  </details>
}
