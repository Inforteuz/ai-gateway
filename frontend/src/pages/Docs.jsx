import { translate, translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { SUPPORT_TELEGRAM } from '../components/supportChat.js'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth, useSite } from '../auth.js'
import { META_FIELD, apiOrigin, isImageOnlyModel, isVideoModel, pickModel, reasoningModels } from '../site.js'
import { CodeBlock, CodeTabs, CopyIcon, useLoad } from '../components/ui.jsx'
import {
  IconArrowRight, IconBook, IconBulb, IconCode, IconDoc, IconHeadset,
  IconLayers, IconLink, IconShield, IconTelegram, IconZap,
} from '../components/icons.jsx'
import { fmtNumber, fmtSom } from '../format.js'
import { snippets } from './snippets.js'

// Every sentence is ONE dictionary entry with {v0}… slots for the <code> parts: fragments glued
// around <code> came out as broken Russian ("Ключ для каждого запроса Authorization отправлено в заголовке").
// Code values live outside tr(...) calls, so the i18n test does not take them for text.
const c = (s) => <code>{s}</code>

// <code> values used in the sentences below
const K = {
  authorization: c('Authorization'),
  sk_sf: c('sk-sf-'),
  model: c('model'),
  messages: c('messages'),
  role: c('role'),
  content: c('content'),
  max_tokens: c('max_tokens'),
  max_completion_tokens: c('max_completion_tokens'),
  stream: c('stream'),
  true: c('true'),
  post_v1_messages: c('POST /v1/messages'),
  post_v1_responses: c('POST /v1/responses'),
  capabilities_reasoning_true: c('capabilities.reasoning: true'),
  reasoning_effort: c('reasoning_effort'),
  capabilities_reasoning_levels: c('capabilities.reasoning_levels'),
  data: c('data:'),
  https: c('https://'),
  b64_json: c('b64_json'),
  images_edit: c('images.edit'),
  mask: c('mask'),
  images: c('images'),
  get_v1_videos_id: c('GET /v1/videos/{id}'),
  get_v1_videos_id_content: c('GET /v1/videos/{id}/content'),
  videos_create_retrieve_download_content: c('videos.create / retrieve / download_content'),
  input_reference: c('input_reference'),
  sf_voice: c('sf_voice'),
  female: c('female'),
  male: c('male'),
  x_sf_voice: c('X-SF-Voice'),
  voice_sample: c('GET /v1/voices/{id}/sample'),
  tools: c('tools'),
  role_tool: c('role: "tool"'),
  x_sf_cache_hit: c('X-SF-Cache: hit'),
  x_sf_fallback_model_1: c('X-SF-Fallback-Model: 1'),
  s503_model_busy: c('503 model_busy'),
  retry_after: c('Retry-After'),
  conditional_verification_true: c('conditional_verification: true'),
  verification: c('verification'),
  x_sf_verified: c('X-SF-Verified'),
  verified_false: c('verified: false'),
  n_1: c('n > 1'),
  data_processing_third_party: c('data_processing: "third_party"'),
  currency_uzs: c('"currency": "UZS"'),
  balance: c('balance'),
  held: c('held'),
  available: c('available'),
  x_sf_cost: c('X-SF-Cost'),
  usage: c('usage'),
  x_sf_balance: c('X-SF-Balance'),
  s429_rate_limit_exceeded: c('429 rate_limit_exceeded'),
  s429_too_many_concurrent: c('429 too_many_concurrent'),
  s503_server_busy: c('503 server_busy'),
  s429_key_limit_reached: c('429 key_limit_reached'),
  x_request_id: c('X-Request-Id'),
}

// Request body limits (backend config: SF_MAX_BODY, SF_MAX_MULTIMODAL_BODY) and the per-file
// limits of the web-chat models (cluster settings: 12 MB a file, 6 files)
const BODY_MB = 2
const BODY_WITH_FILES_MB = 24

// Statuses and codes the gateway really returns (backend/app/gateway.py, billing.py, bodylimit.py)
const ERRORS = [
  ['400', 'invalid_json, invalid_messages, invalid_max_tokens, upstream_rejected', "So'rov noto'g'ri tuzilgan yoki model uni qabul qilmadi. Pul yechilmaydi."],
  ['400', 'face_rejected', "Rasm modeli haqiqiy odamlarni, jumladan taniqli shaxslarni chizmaydi. Tavsifni o'zgartiring. Pul yechilmaydi."],
  ['400', 'context_length_exceeded', "So'rov modelning kontekst chegarasidan oshdi. Suhbat tarixini qisqartiring."],
  ['400', 'unsupported_feature, unsupported_endpoint', "Model bu imkoniyatni (rasm, fayl, vosita) yoki bu endpointni qo'llamaydi."],
  ['401', 'api_key_required, invalid_api_key, revoked_api_key', "Kalit berilmagan, noto'g'ri yoki bekor qilingan."],
  ['402', 'insufficient_balance', "Hisobda mablag' yetarli emas. Hisobni to'ldiring yoki max_tokens ni kamaytiring."],
  ['403', 'account_suspended', "Hisob to'xtatilgan."],
  ['400', 'voice_not_found', "Bunday ovoz yo'q. Ro'yxat GET /v1/voices da."],
  ['404', 'model_not_found', "Bunday model yo'q yoki o'chirilgan. Xato matnida mavjud modellar ro'yxati bor."],
  ['413', 'request_too_large', "So'rov hajmi chegaradan oshdi (2 MB, rasm yoki fayl bilan 24 MB)."],
  ['429', 'rate_limit_exceeded, too_many_concurrent, key_limit_reached', "Chegara oshdi. Retry-After sarlavhasida kutish vaqti (soniya) bor."],
  ['502', 'upstream_error, upstream_failed, generation_failed', "Model javob bermadi yoki javobi buzildi. Pul yechilmaydi, qayta urinib ko'ring."],
  ['503', 'model_busy, model_offline, model_unavailable, server_busy, network_down', "Model band yoki vaqtincha ishlamayapti. Retry-After dagi vaqtdan keyin qayta urinib ko'ring."],
  ['504', 'upstream_timeout', "Model belgilangan vaqtda javob bermadi. Pul yechilmaydi."],
]

// Labels for the capabilities column in the models table
const DOC_CAPS = [
  ['vision', 'rasm tahlili'],
  ['file_input', 'fayl tahlili'],
  ['image_generation', 'rasm yaratish'],
  ['image_editing', 'rasm tahrirlash'],
  ['tool_calling', 'agent'],
]

/** Capability labels of one model: media-only models do not take chat text. */
function capLabels(x) {
  if (isVideoModel(x)) return ['video']
  const caps = DOC_CAPS.filter(([k]) => x.capabilities?.[k]).map(([, v]) => v)
  return isImageOnlyModel(x) ? caps.filter((v) => v !== 'rasm tahlili') : ['matn', ...caps]
}

const SECTIONS = [
  ['boshlash', 'Boshlash', <IconZap key="i" />],
  ['autentifikatsiya', 'Autentifikatsiya', <IconShield key="i" />],
  ['chat', 'Chat so\'rovi', <IconCode key="i" />],
  ['modellar', 'Modellar', <IconLayers key="i" />],
  ['hisob', 'Balans', <IconDoc key="i" />],
  ['narx', 'Narx', <IconBulb key="i" />],
  ['chegaralar', 'Chegaralar', <IconLink key="i" />],
  ['xatolar', 'Xatolar', <IconBook key="i" />],
]

/** Detects which section is visible while scrolling (to highlight the side menu). */
function useActiveSection(ids) {
  const [active, setActive] = useState(ids[0])
  useEffect(() => {
    const pick = () => {
      let cur = ids[0]
      for (const id of ids) {
        const el = document.getElementById(id)
        if (el && el.getBoundingClientRect().top <= 140) cur = id
      }
      // The last sections are short: at the bottom of the page their heading never reaches
      // the top, so the TOC stayed on an earlier one
      const doc = document.documentElement
      if (window.innerHeight + window.scrollY >= doc.scrollHeight - 4) cur = ids[ids.length - 1]
      setActive(cur)
    }
    pick()
    window.addEventListener('scroll', pick, { passive: true })
    window.addEventListener('resize', pick)
    return () => { window.removeEventListener('scroll', pick); window.removeEventListener('resize', pick) }
  }, [ids])
  return active
}

const SECTION_IDS = SECTIONS.map(([id]) => id)

// Lists longer than this are cut with "and N more": the catalog has dozens of models
const LIST_MAX = 6

/** Model ids as comma-separated <code> elements (one fragment, so it can fill a {v0} slot). */
const codeList = (ms, max = LIST_MAX) => {
  const shown = ms.slice(0, max)
  const rest = ms.length - shown.length
  return (
    <>
      {shown.map((x, i) => <span key={x.id}>{i ? ', ' : ''}<code>{x.id}</code></span>)}
      {rest > 0 && <> {tr("va yana {v0} ta", { v0: rest })}</>}
    </>
  )
}

export default function Docs({ inApp }) {
  useLocaleRefresh()
  const active = useActiveSection(SECTION_IDS)
  const { freeMode } = useAuth()
  const { data } = useLoad(() => api.get('/portal/models'), [])
  const site = useSite()
  const items = data?.items || []
  const chatItems = items.filter((x) => !isVideoModel(x) && !isImageOnlyModel(x))
  const m = chatItems[0]
  // Model names in examples come from the catalog: the first model with the required capability
  const model = pickModel(chatItems)
  const leveled = reasoningModels(chatItems)
  const thinkModel = leveled[0]?.id || pickModel(chatItems, 'reasoning')
  const visionModel = pickModel(chatItems, 'vision')
  const fileModel = pickModel(chatItems, 'file_input')
  const imageModels = items.filter((x) => x.capabilities?.image_generation)
  const imageModel = pickModel(items, 'image_generation')
  const imageOnly = items.filter(isImageOnlyModel)
  const editModels = items.filter((x) => x.capabilities?.image_editing)
  const editModel = pickModel(items, 'image_editing')
  const chatEditModels = editModels.filter((x) => !isImageOnlyModel(x))
  const videoModels = items.filter(isVideoModel)
  // A text-to-video model for the sample: image-to-video ones refuse a request without a picture
  const videoModel = pickModel(videoModels.filter((x) => !x.capabilities?.video_image_required).concat(videoModels))
  const toolModel = pickModel(chatItems, 'tool_calling')
  const limits = data?.limits
  const base = apiOrigin(site)
  const statusTo = inApp ? '/app/status' : '/status'
  const example = m ? (1000 * m.price_in_per_1m + 500 * m.price_out_per_1m) / 1_000_000 : 0
  const content = (
    <div className="prose">
      <nav className="crumbs" aria-label={tr("Yo'l")}><span>{tr("Hujjatlar")}</span><i>/</i><span>{tr("Boshlash")}</span></nav>
      <h1 className="docs-title">{tr("{v0} hujjatlari", { v0: <em>{site.brand_name}</em> })}</h1>
      <p>{tr("{v0} OpenAI formatida ishlaydi.", { v0: tr(site.brand_name) })} {tr("Mavjud kutubxonangizda ikkita sozlamani almashtiring:")} <code>base_url</code>, <code>api_key</code>.</p>
      <div className="docs-highlights">
        <div className="mini-card"><span className="mini-card__head">{tr("OpenAI bilan 1:1 mos")}</span><span className="dim small">{tr("Mavjud SDK, prompt va kodlaringiz ishlaydi")}</span></div>
        <div className="mini-card"><span className="mini-card__head">{tr("Bir nechta model")}</span><span className="dim small">{tr("Bitta kalit bilan barcha modellar: matn, rasm va video")}</span></div>
        <div className="mini-card"><span className="mini-card__head">{tr("Tez va ishonchli")}</span><span className="dim small">{tr("Kesh, navbat va zaxira modellar")}</span></div>
        <div className="mini-card"><span className="mini-card__head">{tr("Oddiy integratsiya")}</span><span className="dim small">{tr("Bir necha daqiqada ishga tushiring")}</span></div>
      </div>

      <h2 id="boshlash">{tr("Boshlash")}</h2>
      <p>{tr("Panelning \"API kalitlar\" bo'limida kalit yarating, so'ng so'rov yuboring:")}</p>
      <CodeTabs tabs={snippets(base, 'sk-sf-...', model, tr)} />

      <h2 id="autentifikatsiya">{tr("Autentifikatsiya")}</h2>
      <p>{tr("Kalit har bir so'rovning {v0} sarlavhasida yuboriladi.", { v0: K.authorization })} {tr("Kalit {v0} bilan boshlanadi va to'liq holda faqat yaratilganda bir marta ko'rsatiladi.", { v0: K.sk_sf })}</p>
      <CodeBlock code={'Authorization: Bearer sk-sf-...'} />
      <p>{tr("Kalitni sayt yoki ilovaning ochiq kodiga, ommaviy repozitoriyga qo'ymang: u hisobingizdan pul sarflaydi.")}</p>

      <h2 id="chat">{tr("Chat so'rovi")}</h2>
      <div className="endpoint"><span className="verb">POST</span><code>/v1/chat/completions</code></div>
      <ul>
        <li>{tr("{v0} (majburiy): model id'si, masalan {v1}. Ro'yxat quyidagi jadvalda.", { v0: K.model, v1: c(model) })}</li>
        <li>{tr("{v0} (majburiy): {v1} va {v2} maydonli xabarlar ro'yxati.", { v0: K.messages, v1: K.role, v2: K.content })}</li>
        <li>{tr("{v0} (yoki {v1}): javobdagi tokenlar chegarasi. Berilmasa {v2}, eng ko'pi {v3}.", {
          v0: K.max_tokens, v1: K.max_completion_tokens,
          v2: fmtNumber(limits?.default_max_tokens ?? 4096), v3: fmtNumber(limits?.max_max_tokens ?? 16384),
        })}</li>
        <li>{tr("{v0}: {v1} bo'lsa, javob oqim bilan (SSE) keladi.", { v0: K.stream, v1: K.true })}</li>
        <li>{tr("{v0} va boshqa standart parametrlar modelga uzatiladi.", { v0: <><code>temperature</code>, <code>top_p</code>, <code>stop</code>, <code>tools</code></> })}</li>
      </ul>
      <p>{tr("Anthropic Messages ({v0}) va OpenAI Responses ({v1}) formatidagi so'rovlar ham qabul qilinadi.", { v0: K.post_v1_messages, v1: K.post_v1_responses })}</p>

      <h3>{tr("Fikrlash (o'ylash) rejimi")}</h3>
      <p>{tr("{v0} bo'lgan modellar javob berishdan oldin o'ylaydi: murakkab hisob-kitob, mantiq va kodda aniqroq, lekin sekinroq.", { v0: K.capabilities_reasoning_true })}</p>
      <p>{tr("Darajani {v0} bilan tanlash mumkin bo'lgan modellar uni {v1} ro'yxatida ko'rsatadi. Ro'yxat bo'sh bo'lsa, model qancha o'ylashni o'zi hal qiladi.", { v0: K.reasoning_effort, v1: K.capabilities_reasoning_levels })}
        {leveled.length > 0 && <> {tr("Daraja tanlanadigan modellar: {v0}.", { v0: codeList(leveled) })}</>}</p>
      <CodeBlock code={`resp = client.chat.completions.create(
    model="${thinkModel}",
    messages=[{"role": "user", "content": "${tr("Murakkab masalani bosqichma-bosqich yech: ...")}"}],
    extra_body={"reasoning_effort": "low"},  # none | low | medium | high
)`} />
      <h3>{tr("Oqim (stream)")}</h3>
      <CodeBlock code={`stream = client.chat.completions.create(model="${model}", stream=True,
    messages=[{"role": "user", "content": "${tr("Salom!")}"}])
for chunk in stream:
    if chunk.choices:  # ${tr("oxirgi bo'lakda faqat usage bo'lishi mumkin")}
        print(chunk.choices[0].delta.content or "", end="")`} />
      <p>{tr("Oqimda ham hisob token soniga qarab yuritiladi. Ulanish o'rtada uzilsa, shu paytgacha yaratilgan tokenlar uchun to'lanadi.")}</p>

      <h3>{tr("Rasm va fayl yuborish")}</h3>
      <p>{tr("Rasm yoki hujjat OpenAI formatida {v0} massivi ichida yuboriladi. Qaysi model nimani qabul qilishini quyidagi jadvaldagi {v1} ustuni ko'rsatadi. Imkoniyati yo'q modelga yuborilgan so'rov jim e'tiborsiz qoldirilmaydi, xato bilan qaytadi.", { v0: K.content, v1: <b>{tr("Imkoniyatlar")}</b> })}</p>
      <CodeBlock code={`# ${tr('Rasmni tahlil qilish')}
resp = client.chat.completions.create(
    model="${visionModel}",
    messages=[{"role": "user", "content": [
        {"type": "text", "text": "${tr("Bu rasmda nima bor?")}"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,..."}},
    ]}],
)

# ${tr('Hujjatni tahlil qilish')}
resp = client.chat.completions.create(
    model="${fileModel}",
    messages=[{"role": "user", "content": [
        {"type": "text", "text": "${tr("Bu hisobotda eng yuqori oy qaysi?")}"},
        {"type": "file", "file": {"filename": "report.pdf",
                                  "file_data": "data:application/pdf;base64,..."}},
    ]}],
)`} />
      <ul>
        <li>{tr("Rasm {v0} ko'rinishida yoki ochiq {v1} havola bo'lishi mumkin. Ichki tarmoq manzillari qabul qilinmaydi.", { v0: K.data, v1: K.https })}</li>
        <li>{tr("Bitta fayl 12 MB gacha, bitta so'rovda ko'pi bilan 6 ta fayl. Biriktirmali so'rov tanasi (base64 bilan) {v0} MB dan oshmasligi kerak.", { v0: BODY_WITH_FILES_MB })}</li>
        <li>{tr("Qabul qilinadigan turlar: png, jpeg, webp, gif, bmp, pdf, txt, csv, md, json, doc(x), xls(x).")}</li>
        <li>{tr("Fayl biriktirilgan so'rov uzoqroq davom etadi: dasturingizdagi kutish vaqtini (timeout) kamida 120 soniya qiling.")}</li>
      </ul>

      <h3>{tr("Rasm generatsiyasi")}</h3>
      <div className="endpoint"><span className="verb">POST</span><code>/v1/images/generations</code></div>
      <p>{tr("Natija har doim {v0} ko'rinishida (havola emas) qaytadi, uni to'g'ridan-to'g'ri saqlash yoki ko'rsatish mumkin.", { v0: K.b64_json })}</p>
      <CodeBlock code={`import base64

img = client.images.generate(model="${imageModel}",
                             prompt="${tr("Tog' ustidagi quyosh chiqishi")}", n=1)
open("image.png", "wb").write(base64.b64decode(img.data[0].b64_json))`} />
      <p>{tr("Rasm so'rovi matnga qaraganda sekinroq (odatda 20 soniyadan 2 daqiqagacha): kodingizda kutish vaqtini kamida 180 soniya qiling.")} {imageModels.length > 0
        ? tr("Rasm yaratadigan modellar: {v0}.", { v0: codeList(imageModels, 20) })
        : tr("Rasm yaratish jadvalda {v0} belgisi bor modellarda ishlaydi.", { v0: <b>{tr("rasm yaratish")}</b> })}</p>
      {imageOnly.length > 0 && <p>{tr("Faqat rasm chizadigan modellar ({v0}) chat so'rovini qabul qilmaydi va har bir rasm uchun narxlanadi.", { v0: codeList(imageOnly) })}</p>}

      <h3>{tr("Rasmni tahrirlash")}</h3>
      <div className="endpoint"><span className="verb">POST</span><code>/v1/images/edits</code></div>
      <p>{tr("Rasmni va nimani o'zgartirish kerakligini yuborasiz, javobda yangi rasm qaytadi. OpenAI SDK'ning {v0} usuli ishlaydi ({v1} hozircha qo'llanmaydi).", { v0: K.images_edit, v1: K.mask })}
        {editModels.length > 0 && <> {tr("Rasmni tahrirlaydigan modellar: {v0}.", { v0: codeList(editModels) })}</>}</p>
      <CodeBlock code={`img = client.images.edit(model="${editModel}",
                         image=open("cat.png", "rb"),
                         prompt="${tr("Fonini dengiz sohiliga almashtir")}")
open("result.png", "wb").write(base64.b64decode(img.data[0].b64_json))`} />
      {chatEditModels.length > 0 && <p>{tr("Chatda ham ishlaydi: {v0} modeliga rasm biriktirib \"fonini o'zgartir\" kabi ko'rsatma bersangiz, tahrirlangan rasm javobdagi {v1} maydonida qaytadi.", { v0: c(chatEditModels[0].id), v1: K.images })}</p>}

      {videoModels.length > 0 && (
        <>
          <h3>{tr("Video generatsiyasi")}</h3>
          <div className="endpoint"><span className="verb">POST</span><code>/v1/videos</code></div>
          <p>{tr("Video bir necha daqiqada tayyor bo'ladi, shuning uchun so'rov darhol vazifa qaytaradi. Holatini {v0} bilan tekshiring, tayyor bo'lgach faylni {v1} dan yuklab oling. OpenAI SDK'ning {v2} usullari o'zgarishsiz ishlaydi.", {
            v0: K.get_v1_videos_id, v1: K.get_v1_videos_id_content, v2: K.videos_create_retrieve_download_content,
          })}</p>
          <CodeBlock code={`import time

video = client.videos.create(model="${videoModel}", prompt="${tr("Dengiz bo'yida yugurayotgan ot")}")
while video.status in ("queued", "in_progress"):
    time.sleep(10)
    video = client.videos.retrieve(video.id)
if video.status == "completed":
    client.videos.download_content(video.id).write_to_file("video.mp4")`} />
          <ul>
            <li>{tr("Video modellari: {v0}.", { v0: codeList(videoModels) })}</li>
            <li>{tr("Rasmdan video yasaydigan modellarga rasm {v0} maydonida yuboriladi.", { v0: K.input_reference })}</li>
            <li>{tr("Bitta klip uzunligidan qat'i nazar modelning bitta klip narxida hisoblanadi. Tayyor video 24 soat saqlanadi.")}</li>
          </ul>
        </>
      )}

      <h3>{tr("Motion videoda diktor ovozi")}</h3>
      <div className="endpoint"><span className="verb">GET</span><code>/v1/voices</code></div>
      <p>{tr("Chatda motion video so'rasangiz, diktor ovozi video mazmuniga qarab o'zi tanlanadi va videodan videoga almashadi. Ma'lum bir ovoz kerak bo'lsa, uning identifikatorini {v0} maydonida yoki {v1} sarlavhasida yuboring. Ovozni eshitib ko'rish: {v2}.", {
        v0: K.sf_voice, v1: K.x_sf_voice, v2: K.voice_sample,
      })}</p>
      <CodeBlock code={`voices = client.get("/voices?language=uz", cast_to=object)["data"]
for v in voices:
    print(v["id"], v["gender"], v["age"], v["tone"], v["use"])

resp = client.chat.completions.create(
    model="${toolModel}",
    messages=[{"role": "user", "content": "${tr("Bahor haqida diktorli motion video yasab ber")}"}],
    extra_body={"sf_voice": voices[0]["id"]},
)`} />
      <p>{tr("Identifikator o'rniga {v0} yoki {v1} yuborsangiz, faqat diktorning jinsi belgilanadi.", { v0: K.female, v1: K.male })}</p>

      <h3>{tr("Agent rejimi (vosita chaqirish)")}</h3>
      <p>{tr("Coding agent va subagentlar uchun standart OpenAI {v0} protokoli qo'llab-quvvatlanadi: model vosita chaqiradi, siz natijani {v1} xabari bilan qaytarasiz.", { v0: K.tools, v1: K.role_tool })}</p>
      <CodeBlock code={`resp = client.chat.completions.create(
    model="${toolModel}",
    messages=[{"role": "user", "content": "${tr("main.py dagi xatoni top")}"}],
    tools=[{"type": "function", "function": {
        "name": "read_file",
        "description": "${tr("Fayl mazmunini o'qiydi")}",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}},
                       "required": ["path"]}}}],
)
for call in resp.choices[0].message.tool_calls or []:
    print(call.function.name, call.function.arguments)`} />
      <p>{tr("Agent rejimi barcha modellarda emas: jadvaldagi {v0} belgisiga qarang. Imkoniyati yo'q modelga {v1} yuborilsa, so'rov xato bilan qaytadi.", { v0: <b>{tr("agent")}</b>, v1: K.tools })}</p>

      <h3>{tr("Takroriy so'rovlar (kesh)")}</h3>
      <p>{tr("Ba'zi modellarda bir xil so'rov qisqa vaqt ichida takrorlansa, javob keshdan tezroq qaytadi. Bunday javobda {v0} sarlavhasi va {v1} maydoni bo'ladi. Kesh kaliti butun so'rovdan (system prompt, tarix va biriktirmalar bilan) olinadi, shuning uchun boshqa so'rovning javobi qaytmaydi.", {
        v0: K.x_sf_cache_hit, v1: c(`"${META_FIELD}": {"cache_hit": true}`),
      })}</p>

      <h2 id="modellar">{tr("Modellar")}</h2>
      <div className="endpoint"><span className="verb">GET</span><code>/v1/models</code></div>
      <p>{tr("Mavjud modellar va ularning imkoniyatlari shu yerda (kalit bilan). Har bir modelda quyidagi maydonlar bor:")} <code>context_window</code>, <code>max_output_tokens</code>, <code>capabilities</code>, <code>health</code> (<code>up</code> / <code>down</code> / <code>unknown</code>), <code>maintenance</code>, <code>data_processing</code>, <code>pricing</code>.</p>
      {items.length > 0 && (
        <div className="table-wrap"><table className="table table--models">
          <thead><tr><th>id</th><th>{tr("Kontekst")}</th><th>{tr("Imkoniyatlar")}</th><th>{tr("Fikrlash")}</th><th>{tr("Ma'lumot")}</th></tr></thead>
          <tbody>{items.map((x) => (
            <tr key={x.id}>
              <td className="nowrap"><code>{x.id}</code><div className="dim small">{tr(x.display_name)}</div></td>
              <td className="nowrap">{isVideoModel(x) || isImageOnlyModel(x) || !x.context_window ? '—' : tr("{v0} token", { v0: fmtNumber(x.context_window) })}</td>
              {/* Every chat model handles text; extra capabilities are appended ("—" looked like an empty cell) */}
              <td className="muted small">{capLabels(x).map((v) => tr(v)).join(', ')}</td>
              <td className="muted small">{x.capabilities?.reasoning_levels?.length
                ? x.capabilities.reasoning_levels.join(', ')
                : tr(x.capabilities?.reasoning ? "o'zi tanlaydi" : "yo'q")}</td>
              <td className="nowrap">{x.data_processing === 'third_party'
                ? <span className="tag tag--warn" title={tr("So'rov uchinchi tomon xizmati ishtirokida qayta ishlanadi")}>{tr("uchinchi tomon")}</span>
                : <span className="tag" title={tr("So'rov faqat bizning serverlarimizda qayta ishlanadi")}>{tr("maxfiy")}</span>}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      <h3>{tr("Zaxira model")}</h3>
      <p>{tr("Ba'zi modellar yuklama juda yuqori bo'lganda so'rovni zaxira modelda bajarishi mumkin. Bunday javobda {v0} maydoni (oqimda oxirgi bo'lakda) va {v1} sarlavhasi bo'ladi. Zaxira o'chiq bo'lsa, band model {v2} va {v3} sarlavhasini qaytaradi.", {
        v0: c(`"${META_FIELD}": {"fallback_model": true}`), v1: K.x_sf_fallback_model_1, v2: K.s503_model_busy, v3: K.retry_after,
      })}</p>
      <h3>{tr("Tekshiruvli modellar")}</h3>
      <p>{tr("{v0} bo'lgan modelda (shartlari {v1} maydonida) javob avval yoziladi, keyin ikkinchi model uni tekshirib (xato, hisob-kitob, til) tuzatadi va siz yakuniy javobni olasiz. Javob 2-4 baravar sekinroq keladi. Tekshiruv bajarilganini javobdagi {v2} maydoni va {v3} sarlavhasi ko'rsatadi.", {
        v0: K.conditional_verification_true, v1: K.verification, v2: c(`"${META_FIELD}": {"verified": true}`), v3: K.x_sf_verified,
      })}</p>
      <ul>
        <li>{tr("Tekshiruv ishlamasa (vaqt tugasa, xizmat javob bermasa), xato emas, tekshirilmagan javob {v0} belgisi bilan keladi. Bunday holatda narx modelning sozlamasiga qarab tekshiruvsiz narxga teng bo'lishi mumkin.", { v0: K.verified_false })}</li>
        <li>{tr("Vosita chaqirish ({v0}), JSON rejimi, rasm yuborish va {v1} so'rovlari tekshirilmaydi.", { v0: K.tools, v1: K.n_1 })}</li>
        <li>{tr("Oqimli (stream) so'rovda javob tekshiruv tugagach bo'laklab yuboriladi.")}</li>
        <li>{tr("Bunday modellarda so'rov va javob tekshirish uchun tashqi hamkor modelga yuboriladi ({v0}). Maxfiy ma'lumot yuborishdan oldin shuni hisobga oling. Matnlar bizda saqlanmaydi.", { v0: K.data_processing_third_party })}</li>
      </ul>

      <h2 id="hisob">{tr("Balans")}</h2>
      <div className="endpoint"><span className="verb">GET</span><code>/v1/balance</code></div>
      <p>{tr("Kalit egasining hisobidagi qoldiqni so'mda ({v0}) qaytaradi: {v1} jami, {v2} bajarilayotgan so'rovlar uchun band qilingan qism, {v3} ishlatish mumkin bo'lgan summa. Ilovangizdan qoldiqni kuzatish uchun qulay.", {
        v0: K.currency_uzs, v1: K.balance, v2: K.held, v3: K.available,
      })}</p>

      {freeMode ? (
        <>
          <h2 id="narx">{tr("Narx")}</h2>
          <p>{tr("Xizmat hozircha bepul: so'rovlar uchun pul yechilmaydi. Har bir so'rovning token soni panelda ko'rinadi, {v0} sarlavhasi esa 0 qaytaradi.", { v0: K.x_sf_cost })}</p>
        </>
      ) : (
        <>
          <h2 id="narx">{tr("Narx qanday hisoblanadi")}</h2>
          <p>{tr("Narx = kirish tokenlari × kirish narxi + chiqish tokenlari × chiqish narxi. Token soni modelning o'zi qaytargan {v0} maydonidan olinadi.", { v0: K.usage })}
            {m && <> {tr("Masalan, {v0} uchun 1 000 kirish va 500 chiqish tokeni {v1} turadi.", { v0: tr(m.display_name), v1: fmtSom(example) })}</>}</p>
          <ul>
            <li>{tr("Oqimsiz javobda {v0} va {v1} sarlavhalari so'rov narxini va qolgan balansni so'mda ko'rsatadi.", { v0: K.x_sf_cost, v1: K.x_sf_balance })}</li>
            <li>{tr("So'rov boshlanishida eng ko'p sarflanishi mumkin bo'lgan summa vaqtincha band qilinadi, javobdan keyin haqiqiy summa yechiladi va ortig'i qaytadi.")}</li>
            <li>{tr("O'ylash tokenlari ham chiqish tokeni sifatida hisoblanadi, shuning uchun yuqori daraja bir necha barobar qimmatga tushadi.")}</li>
            <li>{tr("Daraja so'rovdagi {v0} bilan beriladi. Berilmasa, kalit sozlamasidagi daraja yoki modelning o'z standarti qo'llanadi.", { v0: K.reasoning_effort })}</li>
            <li>{tr("Hisob-kitob, mantiq va murakkab kod savollarida o'ylamaydigan modellar xato qilishi mumkin: bunday savollar uchun fikrlaydigan modelni tanlang. Oddiy matn va tarjima uchun arzonroq model yetarli.")}</li>
            <li>{tr("Fikrlaydigan modelda {v0} ni juda kichik qo'ymang (kamida 3000): tokenlar o'ylashga ketib, javob bo'sh qolishi mumkin.", { v0: K.max_tokens })}</li>
            <li>{tr("Rasm va video modellari token bo'yicha emas, har bir rasm yoki klip uchun narxlanadi (narxi katalogda).")}</li>
            <li>{tr("Xato bilan tugagan so'rov uchun pul yechilmaydi.")}</li>
          </ul>
        </>
      )}

      <h2 id="chegaralar">{tr("Chegaralar")}</h2>
      <ul>
        <li>{tr("Har bir kalitga daqiqasiga {v0} ta so'rov. Oshsa, {v1} qaytadi.", { v0: limits?.default_rpm ?? 30, v1: K.s429_rate_limit_exceeded })}</li>
        <li>{tr("Bir kalitdan bir vaqtda {v0} tagacha so'rov. Oshsa, {v1} qaytadi.", { v0: limits?.per_key_concurrent ?? 10, v1: K.s429_too_many_concurrent })}</li>
        <li>{tr("Band paytda so'rov navbatda biroz kutishi mumkin. Navbat juda cho'zilsa, {v0} va {v1} sarlavhasi qaytadi.", { v0: K.s503_server_busy, v1: K.retry_after })}</li>
        <li>{tr("Kalitga oylik sarf chegarasi qo'yish mumkin. U tugasa, {v0} qaytadi.", { v0: K.s429_key_limit_reached })}</li>
        <li>{tr("So'rov tanasi {v0} MB gacha, rasm yoki fayl biriktirilgan bo'lsa {v1} MB gacha.", { v0: BODY_MB, v1: BODY_WITH_FILES_MB })}</li>
      </ul>

      <h2 id="xatolar">{tr("Xatolar")}</h2>
      <p>{tr("Xato javobi OpenAI formatida:")} <code>{'{"error": {"message", "type", "code"}}'}</code></p>
      <div className="table-wrap">
        <table className="table table--errors">
          <thead><tr><th>HTTP</th><th>{tr("code")}</th><th>{tr("Ma'nosi")}</th></tr></thead>
          <tbody>{ERRORS.map(([s, codes, d]) => <tr key={codes}><td><b>{s}</b></td><td><code>{codes}</code></td><td className="muted">{tr(d)}</td></tr>)}</tbody>
        </table>
      </div>
      <p>{tr("Har bir javobda {v0} sarlavhasi bor. Muammo haqida yozganda shu qiymatni ko'rsating: so'rovni tez topishga yordam beradi.", { v0: K.x_request_id })}</p>
    </div>
  )
  const layout = (
    <div className="docs-layout">
      <aside className="docs-aside">
        <nav className="docs-nav" aria-label={tr("Hujjat bo'limlari")}>
          {SECTIONS.map(([id, label, ico]) => (
            <a key={id} href={`#${id}`} className={active === id ? 'is-active' : ''}>{tr(ico)}{tr(label)}</a>
          ))}
        </nav>
        <div className="help-card">
          <span className="ico-chip ico-chip--sm"><IconHeadset /></span>
          <b>{tr("Yana savollaringiz bormi?")}</b>
          <p>{tr("Model javob bermasa, avval kanallar holatini tekshiring. So'rovni kod yozmasdan API qum qutisida sinab ko'rish mumkin.")}</p>
          <Link className="btn btn--small" to={statusTo}>{tr("Kanal holati")} <IconArrowRight /></Link>
          {inApp && <Link className="btn btn--small btn--ghost" to="/app/playground">{tr("API qum qutisi")} <IconArrowRight /></Link>}
          {inApp && <Link className="btn btn--small btn--ghost" to="/app/support"><IconHeadset /> {translate('support.chat')}</Link>}
          <a className="btn btn--small btn--ghost btn-tg" href={SUPPORT_TELEGRAM} target="_blank" rel="noopener noreferrer">
            <IconTelegram /> {translate('support.telegram')}
          </a>
        </div>
      </aside>

      {tr(content)}

      <aside className="docs-toc">
        <div className="docs-toc__box">
          <h4>{tr("Ushbu sahifada")}</h4>
          {SECTIONS.map(([id, label]) => (
            <a key={id} href={`#${id}`} className={active === id ? 'is-active' : ''}>{tr(label)}</a>
          ))}
        </div>
        <div className="docs-toc__box">
          <h4>{tr("Tezkor ma'lumot")}</h4>
          <div className="quick-row">
            <span className="ico-chip ico-chip--sm"><IconLink /></span>
            <div className="who"><b>Base URL</b><span>{base}/v1</span></div>
            <CopyIcon text={`${base}/v1`} />
          </div>
          <div className="quick-row">
            <span className="ico-chip ico-chip--sm"><IconShield /></span>
            <div className="who"><b>{tr("Autentifikatsiya")}</b><span>Bearer sk-sf-...</span></div>
          </div>
          <div className="quick-row">
            <span className="ico-chip ico-chip--sm"><IconZap /></span>
            <div className="who"><b>{tr("Moslik")}</b><span>{tr("OpenAI API formatiga 1:1 mos")}</span></div>
          </div>
          <div className="quick-row">
            <span className="ico-chip ico-chip--sm"><IconDoc /></span>
            <div className="who"><b>{tr("Kontent turi")}</b><span>application/json</span></div>
          </div>
        </div>
      </aside>
    </div>
  )
  return inApp ? layout : <div className="wrap" style={{ padding: '26px 20px 64px' }}>{tr(layout)}</div>
}
