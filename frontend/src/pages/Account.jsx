import { translateText as tr, useLang as useLocaleRefresh, getUsdRate } from '../i18n/index.jsx'
import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { useAuth } from '../auth.js'
import UserAvatar, { squareJpeg } from '../components/Avatar.jsx'
import { CopyButton, CurrencySwitch, PageHead, PasswordInput, useToast } from '../components/ui.jsx'
import { IconShield } from '../components/icons.jsx'
import { fmtDateTime, fmtNumber } from '../format.js'

const MAX_PHOTO = 15 * 1024 * 1024

/** Profile photo: pick, crop to a square in the browser, upload; or remove. */
function PhotoField({ user, onChanged }) {
  useLocaleRefresh()
  const toast = useToast()
  const fileRef = useRef(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function pick(e) {
    const f = e.target.files?.[0]
    e.target.value = ''
    if (!f) return
    setError('')
    if (!/^image\/(png|jpeg|webp)$/.test(f.type)) { setError(tr('Faqat PNG, JPEG yoki WebP rasm.')); return }
    if (f.size > MAX_PHOTO) { setError(tr('Rasm 15 MB dan oshmasligi kerak.')); return }
    setBusy(true)
    try {
      const image = await squareJpeg(f)
      await api.put('/portal/account/avatar', { image })
      await onChanged()
      toast(tr('Profil rasmi yangilandi.'))
    } catch (err) {
      setError(err.message === 'decode' ? tr('Rasmni o‘qib bo‘lmadi.') : err.message)
    } finally { setBusy(false) }
  }

  async function remove() {
    setBusy(true); setError('')
    try { await api.del('/portal/account/avatar'); await onChanged(); toast(tr('Profil rasmi olib tashlandi.')) }
    catch (err) { setError(err.message) } finally { setBusy(false) }
  }

  return (
    <div className="photo-field">
      <UserAvatar user={user} className="avatar avatar--xl" />
      <div className="photo-field__body">
        <b>{tr('Profil rasmi')}</b>
        <span className="hint">{tr('PNG, JPEG yoki WebP. Rasm kvadrat qilib kesiladi.')}</span>
        <div className="photo-field__actions">
          <button type="button" className="btn btn--small btn--primary" disabled={busy} onClick={() => fileRef.current?.click()}>
            {tr(user.avatar ? 'Rasmni almashtirish' : 'Rasm yuklash')}
          </button>
          {user.avatar && <button type="button" className="btn btn--small" disabled={busy} onClick={remove}>{tr('Olib tashlash')}</button>}
        </div>
        {error && <div className="alert alert--error" role="alert">{error}</div>}
      </div>
      <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={pick} />
    </div>
  )
}

/** Recovery codes, shown once right after they are made. */
function RecoveryCodes({ codes, onDone }) {
  useLocaleRefresh()
  return (
    <div className="tfa-codes">
      <p className="hint">{tr('Bu zaxira kodlarni xavfsiz joyga saqlang. Telefon yo‘qolsa, har biri bilan bir marta kirish mumkin. Ular boshqa ko‘rsatilmaydi.')}</p>
      <ol className="tfa-codes__list">{codes.map((c) => <li key={c}><code>{c}</code></li>)}</ol>
      <div className="tfa-actions">
        <CopyButton text={codes.join('\n')} label={tr('Nusxa olish')} small={false} />
        <button type="button" className="btn btn--primary" onClick={onDone}>{tr('Saqladim')}</button>
      </div>
    </div>
  )
}

/** Two-step sign-in: turn on with an authenticator app, turn off or renew recovery codes with a code. */
function TwoFactor() {
  useLocaleRefresh()
  const toast = useToast()
  const [st, setSt] = useState(null)
  const [setup, setSetup] = useState(null)      // { secret, uri, qr_svg } while turning on
  const [codes, setCodes] = useState(null)      // recovery codes to show once
  const [ask, setAsk] = useState('')            // 'off' | 'renew': which action waits for a code
  const [code, setCode] = useState('')
  const [askPw, setAskPw] = useState(false)     // turning on: the current password comes first
  const [pw, setPw] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const turningOff = ask === 'off'

  useEffect(() => { api.get('/portal/account/security').then(setSt).catch((err) => setError(err.message)) }, [])

  const run = async (fn) => {
    setBusy(true); setError('')
    try { await fn() } catch (err) { setError(err.message) } finally { setBusy(false) }
  }
  const begin = (password) => run(async () => {
    setSetup(await api.post('/portal/account/security/2fa/setup', password ? { password } : {}))
    setCode(''); setPw(''); setAskPw(false)
  })
  const start = () => { if (st.has_password) { setAskPw(true); setError('') } else begin('') }
  const startWithPassword = (e) => { e.preventDefault(); begin(pw) }
  const enable = (e) => { e.preventDefault(); run(async () => {
    const r = await api.post('/portal/account/security/2fa/enable', { code })
    setSt(r); setSetup(null); setCode(''); setCodes(r.recovery_codes)
    toast(tr('Ikki bosqichli kirish yoqildi.'))
  }) }
  const confirm = (e) => { e.preventDefault(); run(async () => {
    if (ask === 'off') {
      setSt(await api.post('/portal/account/security/2fa/disable', { code }))
      toast(tr('Ikki bosqichli kirish o‘chirildi.'))
    } else {
      const r = await api.post('/portal/account/security/2fa/recovery', { code })
      setSt(r); setCodes(r.recovery_codes)
    }
    setAsk(''); setCode('')
  }) }

  return (
    <div className="panel tfa">
      <div className="panel-head">
        <div className="panel-head__t" style={{ flex: 1 }}><h2>{tr('Ikki bosqichli kirish')}</h2></div>
        {st && <span className={`tag ${st.totp ? "tag--ok" : ""}`}>{tr(st.totp ? 'Yoqilgan' : 'O‘chiq')}</span>}
      </div>
      {error && <div className="alert alert--error" role="alert">{error}</div>}
      {!st ? null : codes ? <RecoveryCodes codes={codes} onDone={() => setCodes(null)} /> : setup ? (
        <form className="form tfa-setup" onSubmit={enable}>
          <ol className="tfa-steps">
            <li>{tr('Telefoningizga autentifikator ilovasini o‘rnating: Google Authenticator, Microsoft Authenticator yoki boshqasi.')}</li>
            <li>{tr('Ilovada QR kodni skanerlang. Skanerlab bo‘lmasa, kalitni qo‘lda kiriting.')}</li>
            <li>{tr('Ilova ko‘rsatgan 6 xonali kodni pastga yozing.')}</li>
          </ol>
          <div className="tfa-qr">
            <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(setup.qr_svg)}`} alt={tr('QR kod')} width="200" height="200" />
            <div className="tfa-secret">
              <span className="hint">{tr('Kalit')}</span>
              <code>{setup.secret.replace(/(.{4})/g, '$1 ').trim()}</code>
              <CopyButton text={setup.secret} />
            </div>
          </div>
          <label className="field">{tr('Ilovadagi kod')}
            <input className="input tfa-code" value={code} onChange={(e) => setCode(e.target.value)} required autoFocus
                   inputMode="numeric" autoComplete="one-time-code" maxLength={7} placeholder="123456" />
          </label>
          <div className="tfa-actions">
            <button className="btn btn--primary" disabled={busy || code.replace(/\D/g, '').length !== 6}>{tr('Yoqish')}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setSetup(null); setError('') }}>{tr('Bekor qilish')}</button>
          </div>
        </form>
      ) : st.totp ? (
        <div className="form">
          <p className="tfa-lead"><IconShield /> {tr('Kirishda paroldan keyin ilovadagi kod so‘raladi. Google yoki Telegram orqali kirganda ham.')}</p>
          <dl className="kv">
            <dt>{tr('Yoqilgan')}</dt><dd>{fmtDateTime(st.enabled_at)}</dd>
            <dt>{tr('Zaxira kodlar')}</dt><dd>{tr('{v0} ta qoldi', { v0: st.recovery_left })}</dd>
          </dl>
          {ask ? (
            <form className="form" onSubmit={confirm}>
              <label className="field">{tr(turningOff ? 'O‘chirish uchun ilovadagi kodni kiriting' : 'Yangi zaxira kodlar uchun ilovadagi kodni kiriting')}
                <input className="input tfa-code" value={code} onChange={(e) => setCode(e.target.value)} required autoFocus
                       autoComplete="one-time-code" maxLength={12} placeholder={tr('123456 yoki zaxira kod')} />
              </label>
              <div className="tfa-actions">
                <button className={`btn ${turningOff ? 'btn--danger' : 'btn--primary'}`} disabled={busy || code.trim().length < 6}>
                  {tr(turningOff ? 'O‘chirish' : 'Yangi kodlar olish')}
                </button>
                <button type="button" className="btn" disabled={busy} onClick={() => { setAsk(''); setCode(''); setError('') }}>{tr('Bekor qilish')}</button>
              </div>
            </form>
          ) : (
            <div className="tfa-actions">
              <button type="button" className="btn" onClick={() => setAsk('renew')}>{tr('Yangi zaxira kodlar')}</button>
              <button type="button" className="btn btn--danger" onClick={() => setAsk('off')}>{tr('O‘chirish')}</button>
            </div>
          )}
        </div>
      ) : (
        <div className="form">
          <p className="tfa-lead">{tr('Kirishda paroldan keyin telefoningizdagi ilova ko‘rsatgan kod ham so‘raladi. Parolingiz birovga ma’lum bo‘lsa ham, telefoningizsiz hisobga kira olmaydi.')}</p>
          {askPw ? (
            <form className="form" onSubmit={startWithPassword}>
              <label className="field">{tr('Joriy parol')}
                <input className="input" type="password" value={pw} onChange={(e) => setPw(e.target.value)} required autoFocus
                       autoComplete="current-password" maxLength={200} />
              </label>
              <div className="tfa-actions">
                <button className="btn btn--primary" disabled={busy || !pw}>{tr('Davom etish')}</button>
                <button type="button" className="btn" disabled={busy} onClick={() => { setAskPw(false); setPw(''); setError('') }}>{tr('Bekor qilish')}</button>
              </div>
            </form>
          ) : (
            <div className="tfa-actions">
              <button type="button" className="btn btn--primary" disabled={busy} onClick={start}>{tr('Yoqish')}</button>
            </div>
          )}
        </div>
      )}
      {st && st.email_check && st.has_password && !st.totp && !setup && !codes && (
        <p className="hint tfa-note">{tr('{v0} kundan ko‘p kirmasangiz, parol bilan kirishda emailingizga tasdiqlash kodi yuboriladi.', { v0: st.email_days })}</p>
      )}
    </div>
  )
}

export default function Account() {
  useLocaleRefresh()
  const { user, refresh } = useAuth()
  const toast = useToast()
  const [form, setForm] = useState({ current: '', next: '', again: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))

  const submit = async (e) => {
    e.preventDefault(); setError('')
    if (form.next !== form.again) { setError(tr("Yangi parollar bir xil emas.")); return }
    setBusy(true)
    try {
      await api.post('/portal/auth/password', { current: form.current, new: form.next })
      toast(tr("Parol almashtirildi. Boshqa qurilmalardan chiqarildingiz."))
      setForm({ current: '', next: '', again: '' })
    } catch (err) { setError(err.message) } finally { setBusy(false) }
  }

  return (
    <>
      <PageHead eyebrow={tr("Hisob sozlamalari")} title={tr("Profil")} lead={tr("Hisob ma'lumotlaringiz va kirish paroli.")} />
      <div className="account-grid">
      <div className="panel account-card">
        <div className="account-id">
          <h2>{tr("Hisob ma'lumotlari")}</h2>
        </div>
        <PhotoField user={user} onChanged={refresh} />
        <dl className="kv">
          <dt>{tr("Email")}</dt><dd>{tr(user.email)}</dd>
          <dt>{tr("Ism")}</dt><dd>{tr(user.name || '-')}</dd>
          <dt>{tr("Rol")}</dt><dd>{tr(user.role === 'admin' ? tr("Administrator") : tr("Foydalanuvchi"))}</dd>
          {getUsdRate() > 0 && <>
            <dt>{tr("Valyuta")}</dt>
            <dd className="account-cur">
              <CurrencySwitch />
              <span className="hint">{tr("Hisob so'mda yuritiladi. Dollar faqat ko'rsatish uchun, Markaziy bank kursi bo'yicha: 1 $ = {v0} so'm.", { v0: fmtNumber(getUsdRate(), 2) })}</span>
            </dd>
          </>}
        </dl>
      </div>
      <div className="panel">
        <div className="panel-head">
          <div className="panel-head__t" style={{ flex: 1 }}><h2>{tr("Parolni almashtirish")}</h2></div>
        </div>
        <form className="form" onSubmit={submit}>
          {error && <div className="alert alert--error" role="alert">{tr(error)}</div>}
          <label className="field">{tr("Joriy parol")}<PasswordInput required value={form.current} onChange={set('current')} autoComplete="current-password" /></label>
          <label className="field">{tr("Yangi parol")}<PasswordInput required minLength={8} value={form.next} onChange={set('next')} autoComplete="new-password" /><span className="hint">{tr("Kamida 8 ta belgi.")}</span></label>
          <label className="field">{tr("Yangi parolni takrorlang")}<PasswordInput required minLength={8} value={form.again} onChange={set('again')} autoComplete="new-password" /></label>
          <button className="btn btn--primary" disabled={busy}>{tr("Parolni almashtirish")}</button>
        </form>
      </div>
      <TwoFactor />
      </div>
    </>
  )
}
