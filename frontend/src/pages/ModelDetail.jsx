import { translateText as tr, useLang as useLocaleRefresh, modelDescription, translate } from '../i18n/index.jsx'
import { isVideoModel, isImageOnlyModel, isMediaModel } from '../site.js'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth } from '../auth.js'
import { CategoryChart, OverallChart } from '../components/BenchmarkChart.jsx'
import { ErrorNote, Loading, useLoad } from '../components/ui.jsx'
import { MICRO, fmtNumber, fmtPrice, fmtSom } from '../format.js'
import SpeedFigure from '../components/SpeedFigure.jsx'
import { IconArrowLeft } from '../components/icons.jsx'

// Model capabilities, in the user's language, without internal jargon
const CAPS = [
  ['vision', 'Rasmni ko\'radi', 'Rasm yuborib, undagi narsalarni tahlil qildirish mumkin.'],
  ['file_input', 'Fayl o\'qiydi', 'PDF, matn va jadval fayllarini yuborib tahlil qildirish mumkin.'],
  ['image_generation', 'Rasm yaratadi', 'Tavsif bo\'yicha yangi rasm chizadi.'],
  ['image_editing', 'Rasmni tahrirlaydi', 'Yuborilgan rasmni ko‘rsatma bo‘yicha o‘zgartiradi.'],
  ['tool_calling', 'Agent rejimi', 'Dasturingizdagi funksiyalarni o\'zi chaqira oladi.'],
  ['video_generation', 'Video yaratadi', 'Tavsif bo\'yicha qisqa video klip yaratadi.'],
  ['video_image_input', 'Rasmdan video', 'Yuborilgan rasmdan klipni boshlaydi yoki uni namuna sifatida oladi.'],
]

// Typical request: 300 input + 500 output tokens
const SAMPLE_IN = 300
const SAMPLE_OUT = 500

function sampleCost(m) {
  return (SAMPLE_IN * m.price_in_per_1m + SAMPLE_OUT * m.price_out_per_1m) / 1_000_000 / MICRO
}

/** Bar comparison: the larger the value, the longer the bar. */
function CompareBars({ title, note, items, current, value, format, footnote }) {
  useLocaleRefresh()
  const withValue = items.filter((x) => value(x) != null)
  if (withValue.length < 2) return null
  const max = Math.max(...withValue.map(value))
  return (
    <div className="panel" style={{ marginTop: 14 }}>
      <h3 style={{ marginTop: 0, fontSize: '1rem' }}>{tr(title)}</h3>
      {note && <p className="muted small" style={{ marginTop: 4 }}>{tr(note)}</p>}
      <div style={{ display: 'grid', gap: 8, marginTop: 12 }}>
        {withValue.map((x) => {
          const v = value(x)
          const share = max > 0 ? Math.max(0.04, v / max) : 0
          const isCurrent = x.id === current
          return (
            <div key={x.id} style={{ display: 'grid', gridTemplateColumns: '7rem 1fr auto', alignItems: 'center', gap: 10 }}>
              <code className="small" style={{ opacity: isCurrent ? 1 : 0.6 }}>{x.id}</code>
              <div style={{ height: 8, borderRadius: 999, background: 'var(--border)', overflow: 'hidden' }}>
                <div style={{
                  width: `${share * 100}%`, height: '100%', borderRadius: 999,
                  background: isCurrent ? 'var(--primary)' : 'var(--fg-muted)',
                  opacity: isCurrent ? 1 : 0.45,
                }} />
              </div>
              <span className="small nowrap" style={{ opacity: isCurrent ? 1 : 0.6 }}>{format(v)}</span>
            </div>
          )
        })}
      </div>
      {footnote && <p className="muted small" style={{ marginTop: 10 }}>{tr(footnote)}</p>}
    </div>
  )
}

export default function ModelDetail() {
  useLocaleRefresh()
  const { id } = useParams()
  const { freeMode } = useAuth()
  const { data, error, loading, reload } = useLoad(() => api.get('/portal/models'), [])
  const bench = useLoad(() => api.get('/portal/benchmark'), [])
  const list = data?.items || []
  const m = list.find((x) => x.id === id)

  if (loading && !data) return <Loading rows={4} />
  if (error) return <ErrorNote error={error} retry={reload} />
  if (!m) {
    return (
      <>
        <div className="page-head"><div><h1>{tr("Model topilmadi")}</h1></div></div>
        <p className="muted">
          <code>{id}</code> {tr("degan model ro'yxatda yo'q.")} <Link to="/app/catalog">{tr("Modellar ro'yxatiga qaytish")}</Link>
        </p>
      </>
    )
  }

  const caps = CAPS.filter(([k]) => m.capabilities?.[k])
  const measured = m.measured

  return (
    <>
      <div className="page-head">
        <div>
          <Link to="/app/catalog" className="dim small back-link"><IconArrowLeft width="14" height="14" />{tr("Modellar")}</Link>
          <h1 style={{ marginTop: 6 }}>{tr(m.display_name)}</h1>
          <p><code>{m.id}</code> &middot; {modelDescription(m)}</p>
        </div>
      </div>

      {m.maintenance && (
        <div className="panel" style={{ borderColor: 'var(--warn)', marginBottom: 14 }}>
          <b className="small">{tr("Bu modelda texnik ishlar ketyapti")}</b>
          <p className="muted small" style={{ margin: '4px 0 0' }}> {tr("Model ishlaydi, lekin hozir ba'zi so'rovlar xato qaytarishi mumkin. Uzluksiz ish uchun vaqtincha boshqa modelni tanlang.")} </p>
        </div>
      )}

      {m.unavailable && (
        <div className="panel" style={{ borderColor: 'var(--warn)', marginBottom: 14 }}>
          <b className="small">{tr("Model vaqtincha mavjud emas")}</b>
          <p className="muted small" style={{ margin: '4px 0 0' }}>{tr("Oxirgi so'rovlar yiqildi, shuning uchun model vaqtincha o'chirildi. U qayta ishlaganda o'zi yonadi; hozircha boshqa modelni tanlang.")}</p>
        </div>
      )}

      {isVideoModel(m) ? (
      <div className="metric-grid">
        <div className="metric">
          <span className="label">{tr("Klip uzunligi")}</span>
          <b>8</b><span className="trend">{tr("soniya")}</span>
        </div>
        <div className="metric">
          <span className="label">{tr("Sifat")}</span>
          <b>720p</b><span className="trend">{m.id.endsWith('-pro') ? tr('48 FPS') : tr('24 FPS')}</span>
        </div>
        {!freeMode && (
          <div className="metric">
            <span className="label">{tr("Bitta klip narxi")}</span>
            <b>{fmtPrice(m.price_out_per_1m)}</b>
            <span className="trend">{tr("video chiqmasa pul yechilmaydi")}</span>
          </div>
        )}
        <div className="metric">
          <span className="label">{tr("Tayyorlanish vaqti")}</span>
          {m.measured
            ? <><b>{Math.round(m.measured.typical_latency_ms / 1000)}</b><span className="trend">{tr("soniya (o‘rtacha)")}</span></>
            : <><b>~1</b><span className="trend">{tr("daqiqa (o‘rtacha)")}</span></>}
        </div>
      </div>
      ) : isImageOnlyModel(m) ? (
      <div className="metric-grid">
        <div className="metric">
          <span className="label">{tr("Sifat")}</span>
          <b>{m.capabilities?.image_resolution || '2K'}</b><span className="trend">2048 px</span>
        </div>
        {!freeMode && (
          <div className="metric">
            <span className="label">{tr("Bitta rasm narxi")}</span>
            <b>{fmtPrice(m.price_out_per_1m / 1000)}</b>
            <span className="trend">{tr("rasm chiqmasa pul yechilmaydi")}</span>
          </div>
        )}
        <div className="metric">
          <span className="label">{tr("Tayyorlanish vaqti")}</span>
          <b>{m.measured ? Math.round(m.measured.typical_latency_ms / 1000) : '—'}</b><span className="trend">{tr("soniya (o‘rtacha)")}</span>
        </div>
        <div className="metric">
          <span className="label">{tr("Muvaffaqiyat")}</span>
          <b>{m.measured?.success_rate != null ? `${Math.round(m.measured.success_rate * 100)}%` : '—'}</b>
          <span className="trend">{tr("(so‘nggi so‘rovlar)")}</span>
        </div>
      </div>
      ) : (
      <div className="metric-grid">
        <div className="metric">
          <span className="label">{tr("Kontekst oynasi")}</span>
          <b>{fmtNumber(m.context_window)}</b><span className="trend">{tr("token")}</span>
        </div>
        <div className="metric">
          <span className="label">{tr("Javob chegarasi")}</span>
          <b>{fmtNumber(m.max_output_tokens)}</b><span className="trend">{tr("token")}</span>
        </div>
        {!freeMode && (
          <div className="metric">
            <span className="label">{tr("O'rtacha so'rov")}</span>
            <b>{fmtSom(sampleCost(m) * MICRO)}</b>
            <span className="trend">{tr(SAMPLE_IN)} {tr("kirish +")} {tr(SAMPLE_OUT)} {tr("chiqish")}</span>
          </div>
        )}
        {measured && (
          <div className="metric">
            <span className="label">{tr("Odatdagi javob vaqti")}</span>
            <SpeedFigure measured={measured} />
            <span className="trend">{tr("so'nggi")} {tr(measured.samples)} {tr("ta so'rov medianasi")}</span>
          </div>
        )}
      </div>
      )}

      <div className="block">
        <div className="block-head"><h2>{tr("Nimalarni qila oladi")}</h2></div>
        {caps.length === 0 ? (
          <p className="muted small">{tr("Bu model matn bilan ishlaydi: savol-javob, tarjima, matn yozish va tahlil.")}</p>
        ) : (
          <div style={{ display: 'grid', gap: 10 }}>
            {caps.map(([k, label, desc]) => (
              <div className="panel" key={k} style={{ padding: '12px 14px' }}>
                <b className="small">{tr(label)}</b>
                <p className="muted small" style={{ margin: '4px 0 0' }}>{tr(desc)}</p>
              </div>
            ))}
          </div>
        )}
        {m.capabilities?.reasoning_levels?.length > 0 && (
          <p className="muted small" style={{ marginTop: 12 }}> {tr("Fikrlash rejimi: javob berishdan oldin o'ylaydi. Darajalar:")}{' '}
            {m.capabilities.reasoning_levels.join(', ')}.
          </p>
        )}
      </div>

      {(() => {
        const benchItems = bench.data?.items || []
        const own = benchItems.find((x) => x.id === m.id)
        if (!own) return null
        const categories = bench.data?.categories || []
        return (
          <div className="block">
            <div className="block-head">
              <h2>{tr("Qaysi ishlarda kuchli")}</h2>
              <span className="dim small"> {tr("o'z sinovlarimiz ·")} {tr(own.correct)}/{tr(own.total)} {tr("to'g'ri")} </span>
            </div>
            <p className="muted small" style={{ marginTop: 0 }}> {tr("Har bir yo'nalish bo'yicha bir xil topshiriqlar barcha modellarga berildi va javoblar avtomatik tekshirildi. Raqamlar shu sinovdan, tashqi manbalardan emas.")} </p>
            <div className="panel" style={{ marginTop: 12 }}>
              <CategoryChart items={benchItems} categories={categories} highlight={m.id} />
            </div>

            <div className="panel" style={{ marginTop: 12 }}>
              <h3 style={{ marginTop: 0, fontSize: '.95rem' }}>{tr("Umumiy natija")}</h3>
              <OverallChart items={benchItems} highlight={m.id} />
              {bench.data?.updated_at && (
                <p className="muted small" style={{ marginTop: 6, marginBottom: 0 }}> {tr("Oxirgi sinov:")} {new Date(bench.data.updated_at * 1000).toLocaleDateString('uz-UZ')}
                </p>
              )}
            </div>
          </div>
        )
      })()}

      {/* Speed, context and per-token price describe text models; a clip or picture has its own figures above */}
      {!isMediaModel(m) && (
      <div className="block">
        <div className="block-head">
          <h2>{tr("Boshqa modellar bilan taqqoslash")}</h2>
          <span className="dim small">{tr("barcha ko'rsatkichlar haqiqiy o'lchovdan")}</span>
        </div>

        <CompareBars
          title={tr("Javob tezligi")}
          note="So'nggi so'rovlarning medianasi: bitta tasodifiy kechikish ko'rsatkichni buzmaydi. Qisqa ustun — tezroq."
          items={list.filter((x) => x.measured)}
          current={m.id}
          value={(x) => x.measured?.typical_latency_ms}
          format={(v) => `${(v / 1000).toFixed(1)} s`}
          footnote="Bu yerda ustun qancha qisqa bo'lsa, model shuncha tez javob beradi."
        />

        <CompareBars
          title={tr("Kontekst oynasi")}
          note="Bitta so'rovda model qancha matnni bir vaqtda ko'ra oladi."
          items={list.filter((x) => !isVideoModel(x))}
          current={m.id}
          value={(x) => x.context_window}
          format={(v) => `${fmtNumber(v)} token`}
        />

        {!freeMode && (
          <CompareBars
            title={tr("O'rtacha so'rov narxi")}
            note={tr("{v0} kirish va {v1} chiqish tokeni uchun.", { v0: (SAMPLE_IN), v1: (SAMPLE_OUT) })}
            items={list.filter((x) => !isVideoModel(x))}
            current={m.id}
            value={sampleCost}
            format={(v) => fmtSom(v * MICRO)}
          />
        )}
      </div>
      )}

      {(m.data_processing === 'third_party' || m.outage_data_processing === 'third_party') && (
        <div className="block">
          <div className="block-head"><h2>{tr("Maxfiylik")}</h2></div>
          <div className="panel">
            {m.outage_data_processing === 'third_party' ? (
              <p className="muted small" style={{ margin: 0 }}>{translate('privacy.outageProcessing')}</p>
            ) : <p className="muted small" style={{ margin: 0 }}> {tr("Bu modelda so'rov mazmuni javob tayyorlash uchun hamkor xizmatga ham yuboriladi. Matnlar bizda saqlanmaydi, lekin maxfiy ma'lumot yuborishdan oldin shuni hisobga oling. Faqat o'z serverimizda ishlaydigan modellar uchun bu yozuv ko'rinmaydi.")} </p>}
          </div>
        </div>
      )}

      <div className="block">
        <div className="block-head"><h2>{tr("Qanday ishlatish")}</h2></div>
        <div className="panel">
          <pre className="code" style={{ margin: 0 }}>{isVideoModel(m) ? `video = client.videos.create(model="${m.id}", prompt="${tr("Tog' ustidagi quyosh chiqishi")}")
while video.status in ("queued", "in_progress"):
    time.sleep(10)
    video = client.videos.retrieve(video.id)
client.videos.download_content(video.id).write_to_file("klip.mp4")` : isImageOnlyModel(m) ? `img = client.images.generate(model="${m.id}",
                            prompt="${tr("Tog' ustidagi quyosh chiqishi")}", n=1)
open("rasm.png", "wb").write(base64.b64decode(img.data[0].b64_json))` : `client.chat.completions.create(
    model="${m.id}",
    messages=[{"role": "user", "content": "Salom!"}],
)`}</pre>
        </div>
        <p className="muted small" style={{ marginTop: 10 }}> {tr("To'liq misollar")} <Link to="/app/docs">{tr("Hujjatlar")}</Link> {tr("sahifasida.")} </p>
      </div>
    </>
  )
}
