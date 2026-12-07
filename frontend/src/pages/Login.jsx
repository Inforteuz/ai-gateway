import { translateText as tr, useLang as useLocaleRefresh, getUsdRate, getLang } from '../i18n/index.jsx'
import { useEffect, useState } from 'react'
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth, useSite } from '../auth.js'
import { LangSwitch, Logo, PasswordInput, useChooseCurrency } from '../components/ui.jsx'
import { useT } from '../i18n/index.jsx'
import AuthArt from '../components/AuthArt.jsx'
import SocialLogin, { oauthErrorText } from '../components/SocialLogin.jsx'
import { TermsDialog } from '../components/TermsDialog.jsx'
import { CaptchaNotice, useCaptcha } from '../components/Captcha.jsx'
import { IconArrowRight, IconCheck, IconLock, IconMail, IconShield, IconUser } from '../components/icons.jsx'


const POINTS = ['login.point1', 'login.point2', 'login.point3']

/** Sign-up: the currency the console shows amounts in. Stored on the account; changeable in
 * Profile and with the switch in the bar. Money itself is always kept in so'm. */
function CurrencyPick() {
  const { currency } = useLocaleRefresh()
  const choose = useChooseCurrency()
  if (!(getUsdRate() > 0)) return null
  return (
    <div className="auth-field">
      <span className="lbl" id="cur-lbl">{tr('Narxlarni qaysi valyutada ko‘rsatamiz?')}</span>
      <div className="auth-cur" role="radiogroup" aria-labelledby="cur-lbl">
        {[['uzs', tr("So'm"), 'UZS'], ['usd', tr('Dollar'), 'USD']].map(([c, name, code]) => (
          <button key={c} type="button" role="radio" aria-checked={currency === c} className={currency === c ? 'is-on' : ''}
                  onClick={() => choose(c)}><b>{name}</b><small>{code}</small></button>
        ))}
      </div>
      <span className="hint">{tr('Keyin Profil sahifasida yoki yuqoridagi tugma bilan o‘zgartirasiz.')}</span>
    </div>
  )
}

/** Second step of a sign-in: the authenticator code, or the code emailed after a long absence.
 * `step` is what the server sent: { kind: 'totp' | 'email', email, resend_in }. */
function CodeStep({ step, onStep, onDone, onCancel }) {
  useLocaleRefresh()
  const [code, setCode] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [wait, setWait] = useState(step.resend_in || 0)
  const email = step.kind === 'email'

  useEffect(() => { setWait(step.resend_in || 0) }, [step])
  useEffect(() => {
    if (wait <= 0) return undefined
    const id = setTimeout(() => setWait((w) => w - 1), 1000)
    return () => clearTimeout(id)
  }, [wait])

  const submit = async (e) => {
    e.preventDefault()
    setBusy(true); setError('')
    try {
      await api.post('/portal/auth/login/verify', { code })
      await onDone()
    } catch (err) {
      if (err.code === 'login_step_expired') { onCancel(err.message); return }
      setError(err.message); setCode('')
    } finally { setBusy(false) }
  }

  const resend = async () => {
    setBusy(true); setError('')
    try { const r = await api.post('/portal/auth/login/resend', { lang: getLang() }); onStep(r.step) }
    catch (err) {
      if (err.code === 'login_step_expired' || err.code === 'code_send_limit') { onCancel(err.message); return }
      setError(err.message)
    } finally { setBusy(false) }
  }

  return (
    <form className="auth-box" onSubmit={submit}>
      <div className="auth-box__head">
        <span className="auth-step-icon" aria-hidden="true">{email ? <IconMail /> : <IconShield />}</span>
        <h1>{tr(email ? 'Emailingizni tekshiring' : 'Ilovadagi kodni kiriting')}</h1>
        <p>
          {email
            ? tr('Bir necha kundan beri kirmagansiz, shuning uchun {v0} manziliga 6 xonali kod yubordik. Kod 10 daqiqa amal qiladi.', { v0: step.email })
            : tr('Autentifikator ilovasini oching va 6 xonali kodni kiriting. Telefon yonida bo‘lmasa, zaxira kodlardan birini kiriting.')}
        </p>
      </div>
      {error && <div className="alert alert--error" role="alert">{error}</div>}
      <label className="auth-field">
        <span className="lbl">{tr(email ? 'Emaildagi kod' : 'Kod')}</span>
        <span className="in-wrap">
          <IconLock className="lead" />
          <input className="input auth-code" value={code} onChange={(e) => setCode(e.target.value)} required autoFocus
                 autoComplete="one-time-code" inputMode={email ? 'numeric' : 'text'} maxLength={email ? 6 : 12}
                 placeholder={email ? '123456' : tr('123456 yoki zaxira kod')} spellCheck={false} />
        </span>
      </label>
      <button className="btn btn--primary btn--large auth-submit" disabled={busy || code.trim().length < 6}>
        {tr(busy ? 'Tekshirilmoqda…' : 'Kirish')} {!busy && <IconArrowRight />}
      </button>
      <div className="auth-row auth-row--step">
        {email
          ? <button type="button" className="auth-link" disabled={busy || wait > 0} onClick={resend}>
              {wait > 0 ? tr('Kodni qayta yuborish ({v0} s)', { v0: wait }) : tr('Kodni qayta yuborish')}
            </button>
          : <span />}
        <button type="button" className="auth-link" disabled={busy} onClick={() => onCancel('')}>{tr('Boshqa hisob bilan kirish')}</button>
      </div>
      {email && <p className="auth-foot dim">{tr('Xat kelmasa, Spam papkasini tekshiring.')}</p>}
    </form>
  )
}

export default function Login() {
  const { currency } = useLocaleRefresh()
  const { user, loading, registrationOpen, refresh } = useAuth()
  const site = useSite()
  const t = useT()
  const nav = useNavigate()
  const loc = useLocation()
  const [params] = useSearchParams()
  // The landing page's "Sign up free" button opens this mode directly.
  const [mode, setMode] = useState(params.get('mode') === 'register' ? 'register' : 'login')
  const [form, setForm] = useState({ email: '', password: '', name: '', again: '' })
  const [remember, setRemember] = useState(true)
  const [agree, setAgree] = useState(false)
  const [showTerms, setShowTerms] = useState(false)
  // If the Google/Telegram flow fails, the server redirects back here with a
  // code (the message text lives in the frontend, see SocialLogin.jsx).
  const [oauthCode, setOauthCode] = useState(() => params.get('oauth_error'))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  // A sign-in waiting for its second step (code from the app or from the email)
  const [step, setStep] = useState(null)
  const register = mode === 'register'

  // After a Google/Telegram redirect (?step=1) or a reload, ask whether a second step is waiting.
  useEffect(() => {
    let alive = true
    api.get('/portal/auth/login/step').then((r) => { if (alive && r.step) setStep(r.step) }).catch(() => {})
    return () => { alive = false }
  }, [])
  // reCAPTCHA v3 (invisible): a token is fetched on every submit. For sign-in
  // the server decides whether to check it (always, or after N failures).
  const captcha = useCaptcha()

  if (!loading && user) return <Navigate to={loc.state?.from?.startsWith('/app') ? loc.state.from : '/app'} replace />

  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))
  const finish = async () => {
    await refresh()
    nav(loc.state?.from?.startsWith('/app') ? loc.state.from : '/app', { replace: true })
  }
  const cancelStep = async (message) => {
    setStep(null); setError(message || ''); setOauthCode(null)
    setForm((f) => ({ ...f, password: '' }))
    try { await api.post('/portal/auth/login/cancel') } catch { /* the cookie runs out anyway */ }
  }
  const toggleMode = () => {
    setMode(register ? 'login' : 'register')
    setError(''); setOauthCode(null)
  }

  const submit = async (e) => {
    e.preventDefault()
    if (register && form.password !== form.again) { setError(t('login.mismatch')); setOauthCode(null); return }
    setBusy(true); setError(''); setOauthCode(null)
    try {
      const token = await captcha.getToken(register ? 'register' : 'login')
      const extra = token ? { captcha_token: token } : {}
      const body = register
        ? { email: form.email, name: form.name, password: form.password, currency, accept_terms: agree, ...extra }
        // `remember` is not read by the server yet: session lifetime comes from
        // settings. It is sent ahead of time so the frontend needs no change
        // once the backend supports it.
        : { email: form.email, password: form.password, remember, lang: getLang(), ...extra }
      const r = await api.post(register ? '/portal/auth/register' : '/portal/auth/login', body)
      if (r?.step) { setStep(r.step); return }
      await finish()
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="auth">
      <aside className="auth-side">
        <div className="auth-side__top">
          <Link to="/" className="brand brand--rail">
            <Logo />
            <span><b>{tr(site.brand_name)}</b><small>AI API</small></span>
          </Link>
          <span className="auth-badge"><i aria-hidden="true" />{tr("v2.0 ·")} {t('login.badge')}</span>
        </div>

        <div className="quote">
          <h2>{t('login.quote')}<br /><em>{t('login.quoteAccent')}</em></h2>
          <p>{t('login.quoteText')}</p>
          <ul className="auth-points">
            {POINTS.map((k) => (
              <li key={k}><span className="auth-tick"><IconCheck /></span>{t(k)}</li>
            ))}
          </ul>
        </div>

        <AuthArt />
      </aside>

      <div className="auth-form">
        <div className="auth-lang"><LangSwitch /></div>
        {step ? <CodeStep step={step} onStep={setStep} onDone={finish} onCancel={cancelStep} /> : (
        <form className="auth-box" onSubmit={submit}>
          <div className="auth-box__head">
            <h1>{tr(register ? t('login.register') : t('login.signIn'))}</h1>
            <p>
              {tr(register
                ? t('login.registerLead')
                : t('login.signInLead', { brand: site.brand_name }))}
            </p>
          </div>

          {(error || oauthCode) && <div className="alert alert--error" role="alert">{tr(error || oauthErrorText(t, oauthCode))}</div>}

          {register && (
            <label className="auth-field">
              <span className="lbl">{t('login.name')}</span>
              <span className="in-wrap">
                <IconUser className="lead" />
                <input className="input" value={form.name} onChange={set('name')}
                       autoComplete="name" maxLength={80} placeholder={t('login.namePh')} />
              </span>
            </label>
          )}

          <label className="auth-field">
            <span className="lbl">{t('login.email')}</span>
            <span className="in-wrap">
              <IconMail className="lead" />
              <input className="input" type="email" required value={form.email} onChange={set('email')}
                     autoComplete="email" autoFocus placeholder="you@example.com" />
            </span>
          </label>

          <label className="auth-field">
            <span className="lbl">{t('login.password')}</span>
            <span className="in-wrap">
              <IconLock className="lead" />
              <PasswordInput required minLength={register ? 8 : 1}
                             value={form.password} onChange={set('password')}
                             autoComplete={register ? 'new-password' : 'current-password'}
                             placeholder={register ? t('login.passwordMin', { n: 8 }) : t('login.passwordPh')} />
            </span>
          </label>

          {register && (
            <label className="auth-field">
              <span className="lbl">{t('login.confirm')}</span>
              <span className="in-wrap">
                <IconLock className="lead" />
                <PasswordInput required minLength={8} value={form.again} onChange={set('again')}
                               autoComplete="new-password" placeholder={t('login.confirmPh')} />
              </span>
            </label>
          )}

          {register && <CurrencyPick />}

          {register ? (
            <label className="check auth-check">
              <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} required />
              <span>
                {t('login.agree', {
                  terms: <a href="/terms" onClick={(e) => { e.preventDefault(); setShowTerms(true) }}>{t('login.terms')}</a>,
                  privacy: <Link to="/privacy">{t('login.privacy')}</Link>,
                })}
              </span>
            </label>
          ) : (
            <div className="auth-row">
              <label className="check">
                <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
                <span>{t('login.remember')}</span>
              </label>
              <Link to="/reset-password" className="auth-link">{t('login.forgot')}</Link>
            </div>
          )}

          <button className="btn btn--primary btn--large auth-submit" disabled={busy}>
            {tr(busy ? t('login.wait') : <>{tr(register ? t('login.submitRegister') : t('login.submitSignIn'))} <IconArrowRight /></>)}
          </button>

          <SocialLogin mode={mode} />
          {captcha.config && <CaptchaNotice />}

          {registrationOpen && (
            <p className="auth-foot">
              {tr(register ? t('login.haveAccount') : t('login.noAccount'))}{' '}
              <button type="button" className="auth-link" onClick={toggleMode}>
                {tr(register ? t('login.submitSignIn') : t('login.registerCta'))}
              </button>
            </p>
          )}
          {!registrationOpen && (
            <p className="auth-foot dim">
              {t('login.closed')}
            </p>
          )}
        </form>
        )}
        {showTerms && <TermsDialog onClose={() => setShowTerms(false)} onAccept={() => { setAgree(true); setShowTerms(false) }} />}
      </div>
    </div>
  )
}
