// The user's support chat: write to the administrators and see their replies appear here.
// The site's Telegram bot is offered next to it for anything urgent.
import { useCallback } from 'react'
import { NotifyPermission } from '../components/SupportAlerts.jsx'
import SupportChat from '../components/SupportChat.jsx'
import { IconHeadset, IconTelegram } from '../components/icons.jsx'
import { PageHead } from '../components/ui.jsx'
import { SUPPORT_TELEGRAM, announceUnread } from '../components/supportChat.js'
import { useT } from '../i18n/index.jsx'
import '../components/support.css'

export function TelegramButton({ className = 'btn btn--small' }) {
  const t = useT()
  return (
    <a className={`${className} btn-tg`} href={SUPPORT_TELEGRAM} target="_blank" rel="noopener noreferrer">
      <IconTelegram /> {t('support.telegram')}
    </a>
  )
}

export default function Support() {
  const t = useT()
  const onData = useCallback((r) => announceUnread(r.unread || 0), [])
  const hello = (
    <div className="sc-hello">
      <span className="sc-hello__ico"><IconHeadset /></span>
      <b>{t('support.emptyTitle')}</b>
      <p>{t('support.emptyHint')}</p>
    </div>
  )
  return (
    <div className="support-page">
      <PageHead title={t('support.nav')} lead={t('support.lead')} action={<TelegramButton />} />
      <div className="support-layout">
        <section className="sc-panel" aria-label={t('support.team')}>
          <header className="sc-head">
            <span className="sc-head__ava"><IconHeadset /></span>
            <span className="sc-head__who">
              <b>{t('support.team')}</b>
              <span className="sc-online">{t('support.teamHint')}</span>
            </span>
            <NotifyPermission />
          </header>
          <SupportChat path="/portal/account/support" side="user" onData={onData} empty={hello} />
        </section>
        <aside className="support-aside">
          <div className="support-card">
            <h2>{t('support.tipsTitle')}</h2>
            <ul>
              <li>{t('support.tip1')}</li>
              <li>{t('support.tip2')}</li>
              <li>{t('support.tip3')}</li>
            </ul>
          </div>
          <div className="support-card">
            <h2>{t('support.tgTitle')}</h2>
            <p>{t('support.tgHint')}</p>
            <TelegramButton />
          </div>
        </aside>
      </div>
    </div>
  )
}
