import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
// Terms of use.
//
// Like the privacy policy, this must match the actual behavior of the code.
// Places checked:
//   - billing: an amount is held at the start of a request and the actual
//     cost is charged after the response; nothing is charged if the model
//     returns an error (`gateway.py`);
//   - `abuse.py`: free credit once per IP; a key used from many places gets
//     rate-reduced;
//   - rate limit: per-key requests per minute, 429 with `Retry-After`;
//   - stand-in model: a failed request may be answered by another model, never at a higher
//     price (`gateway.py` fallback, `routing.price_ceiling`). Infrastructure is not named.
// TERMS_VERSION in backend/app/common.py names this text: change it when the terms change,
// and every user is shown them again to accept.
import { useSite } from '../auth.js'
import { ContactSection, LegalPage, LegalSection } from '../components/Legal.jsx'

export const TERMS_UPDATED = '05.12.2026'

export default function Terms() {
  useLocaleRefresh()
  return (
    <LegalPage
      title={[tr("Foydalanish"), tr("shartlari")]}
      lead={tr("Xizmatdan foydalanganingizda quyidagi shartlarga rozilik bildirgan hisoblanasiz.")}
    >
      <TermsBody />
    </LegalPage>
  )
}

/** The terms themselves: the page above, the sign-up form and the sign-in prompt show the same text. */
export function TermsBody() {
  useLocaleRefresh()
  const site = useSite()
  return (
    <>
      <p className="muted small">{tr("Oxirgi yangilanish: {v0}", { v0: TERMS_UPDATED })}</p>

      <LegalSection num={1} title={tr("Xizmat nima")}>
        <p>
          {tr(site.brand_name)} {tr("— OpenAI API bilan mos keluvchi shlyuz. Siz mavjud kodingizni o'zgartirmasdan, faqat manzil va kalitni almashtirib ishlatishingiz mumkin. Modellar ro'yxati, imkoniyatlari va narxlari katalog sahifasida ochiq turadi.")} </p>
      </LegalSection>

      <LegalSection num={2} title={tr("Hisob va kalitlar")}>
        <ul>
          <li>{tr("Bir shaxs uchun bitta hisob. Soxta hisoblar orqali bepul kreditni qayta olish taqiqlanadi.")}</li>
          <li> {tr("API kalitingiz — sizning mas'uliyatingizda. Uni ommaviy repozitoriyga, frontend kodiga yoki boshqa odamga bermang. Kalit bilan qilingan har qanday so'rov sizning hisobingizdan yechiladi.")} </li>
          <li> {tr("Bitta kalit ko'p joydan ishlatilayotgani aniqlansa, uning tezligi avtomatik pasaytiriladi. Har bir foydalanuvchi uchun alohida kalit yarating.")} </li>
        </ul>
      </LegalSection>

      <LegalSection num={3} title={tr("To'lov va hisob-kitob")}>
        <ul>
          <li> {tr("Narx token bo'yicha hisoblanadi: kirish tokenlari × kirish narxi + chiqish tokenlari × chiqish narxi. Joriy narxlar katalogda.")} </li>
          <li> {tr("So'rov boshida eng ko'p sarflanishi mumkin summa vaqtincha band qilinadi, javobdan keyin haqiqiy summa yechiladi va qolgani qaytariladi.")} </li>
          <li> {tr("Model javob bermasa yoki xato qaytarsa,")} <b>{tr("pul yechilmaydi")}</b>.
          </li>
          <li> {tr("Ro'yxatdan o'tganda beriladigan bepul kredit bir foydalanuvchiga bir marta beriladi va pulga aylantirilmaydi.")} </li>
          <li> {tr("Bitta tarmoq (IP manzil) dan bepul kredit faqat birinchi ro'yxatdan o'tgan hisobga beriladi; shu manzildan ochilgan keyingi hisoblar kreditsiz ochiladi.")} </li>
        </ul>
      </LegalSection>

      <LegalSection num={4} title={tr("Modellar mavjudligi")}>
        <p> {tr("Tanlangan model vaqtincha ishlamay qolsa yoki javob bera olmasa, so'rovingiz to'xtab qolmasligi uchun u imkoniyatlari unga yaqin boshqa model orqali bajarilishi mumkin.")} </p>
        <ul>
          <li>{tr("Bunday javobning uslubi va sifati tanlangan modelnikidan biroz farq qilishi mumkin.")}</li>
          <li>{tr("Narx tanlangan model narxidan oshmaydi.")}</li>
          <li>{tr("So'rov boshqa model orqali ham bajarilmasa, xato qaytadi va pul yechilmaydi.")}</li>
        </ul>
      </LegalSection>

      <LegalSection num={5} title={tr("Taqiqlangan foydalanish")}>
        <p>{tr("Xizmatdan quyidagilar uchun foydalanish mumkin emas:")}</p>
        <ul>
          <li>{tr("Qonunga xilof, zarar keltiruvchi yoki boshqalarning huquqini buzuvchi mazmun yaratish.")}</li>
          <li>{tr("Spam, firibgarlik yoki boshqa shaxs nomidan soxta xabar tarqatish.")}</li>
          <li>{tr("Xizmatga ataylab ortiqcha yuklama berish yoki chegaralarni aylanib o'tishga urinish.")}</li>
          <li>{tr("Kalitni qayta sotish yoki xizmatni o'z nomingizdan qayta sotish (alohida kelishuvsiz).")}</li>
        </ul>
        <p className="muted small"> {tr("Bu shartlar buzilsa, hisob to'xtatilishi yoki bloklanishi mumkin. Jiddiy bo'lmagan hollarda avval ogohlantiramiz.")} </p>
      </LegalSection>

      <LegalSection num={6} title={tr("Tezlik chegaralari")}>
        <p> {tr("Har bir kalit uchun daqiqasiga so'rovlar soni cheklangan. Chegaradan oshsangiz javobda")} <code>429</code> {tr("kodi va")} <code>Retry-After</code> {tr("sarlavhasi qaytadi — mijozingiz shunga qarab kutib qayta yuborishi kerak. Qisqa portlashlarda so'rov rad etilmaydi, bir necha soniya kutiladi.")} </p>
      </LegalSection>

      <LegalSection num={7} title={tr("Uzilishlar va kafolat")}>
        <p> {tr("Xizmat \"qanday bo'lsa shundayligicha\" taqdim etiladi. Biz uzluksiz ishlashga harakat qilamiz va uzilishlarni holat sahifasida ochiq ko'rsatamiz, lekin to'xtab qolish ehtimolini butunlay istisno qila olmaymiz. Shu sababli xizmat hayot va sog'liqqa bevosita ta'sir qiluvchi tizimlarda yagona tayanch sifatida ishlatilmasligi kerak.")} </p>
        <p className="muted small"> {tr("Javoblarning to'g'riligi kafolatlanmaydi — sun'iy intellekt xato qilishi mumkin. Muhim qarorlarda javobni tekshiring.")} </p>
      </LegalSection>

      <LegalSection num={8} title={tr("O'zgarishlar")}>
        <p> {tr("Narxlar va shartlar o'zgarishi mumkin. Narx oshsa yoki shartlar jiddiy o'zgarsa, oldindan xabar beramiz. Siyosat bilan rozi bo'lmasangiz, xizmatdan foydalanishni to'xtatishingiz va qolgan balansni qaytarishni so'rashingiz mumkin.")} </p>
      </LegalSection>
      <ContactSection num={9} />
    </>
  )
}
