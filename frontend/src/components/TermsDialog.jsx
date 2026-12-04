import { useState } from 'react'
import { createPortal } from 'react-dom'
import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { api } from '../api.js'
import { useAuth } from '../auth.js'
import { TermsBody } from '../pages/Terms.jsx'
import { Modal } from './ui.jsx'

// The terms of use inside a dialog, read where they are accepted (owner's call 2026-12-05).

function TermsScroll() {
  return (
    <div className="legal terms-scroll" style={{ maxHeight: '55vh', overflowY: 'auto', margin: '4px 0 14px', paddingRight: 6 }}>
      <div className="legal-body"><TermsBody /></div>
    </div>
  )
}

/** Sign-up form: the terms to read; "Accept" ticks the form's box. */
export function TermsDialog({ onClose, onAccept }) {
  useLocaleRefresh()
  // A portal: the sign-up page's columns make their own stacking context, and the form showed through
  return createPortal(
    <Modal wide title={tr("Foydalanish shartlari")} onClose={onClose} actions={<>
      <button type="button" className="btn" onClick={onClose}>{tr("Yopish")}</button>
      <button type="button" className="btn btn--primary" onClick={onAccept}>{tr("Qabul qilaman")}</button>
    </>}>
      <TermsScroll />
    </Modal>,
    document.body,
  )
}

/** After sign-in, for an account that has not accepted the terms in force (Google and
 * Telegram sign-ups, accounts older than the terms). No way past it but to accept or sign out. */
export function TermsGate() {
  useLocaleRefresh()
  const { refresh, logout } = useAuth()
  const [agree, setAgree] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const accept = async () => {
    setBusy(true); setError('')
    try { await api.post('/portal/auth/accept-terms'); await refresh() } catch (e) { setError(e.message || tr("Xatolik yuz berdi.")) }
    setBusy(false)
  }
  return createPortal(
    <Modal wide title={tr("Foydalanish shartlari")} actions={<>
      <button type="button" className="btn" disabled={busy} onClick={logout}>{tr("Chiqish")}</button>
      <button type="button" className="btn btn--primary" disabled={!agree || busy} onClick={accept}>{tr("Davom etish")}</button>
    </>}>
      <p className="muted">{tr("Davom etishdan oldin foydalanish shartlarini o'qib chiqing va qabul qiling.")}</p>
      <TermsScroll />
      <label className="check">
        <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
        <span>{tr("Shartlarni o'qib chiqdim va qabul qilaman")}</span>
      </label>
      {error && <p className="error small">{tr(error)}</p>}
    </Modal>,
    document.body,
  )
}
