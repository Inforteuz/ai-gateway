import { translateText as tr } from '../i18n/index.jsx'
import {
  IconActivity, IconBell, IconBook, IconChart, IconChat, IconGauge, IconGift, IconHeadset, IconHome, IconInbox,
  IconKey, IconLayers, IconList, IconReceipt, IconServer, IconSettings, IconShield, IconSignal, IconUsers,
  IconWallet, IconZap,
} from './icons.jsx'

/**
 * Every page of the cabinet, once: the sidebar draws these groups and the quick search
 * (CommandPalette.jsx) finds them. `badge` names a counter the shell keeps. `words` are extra
 * search words, in any language: people type what they remember, not the exact menu label.
 */
export function navGroups({ t, freeMode, isAdmin }) {
  const main = [
    { to: '/app', end: true, Icon: IconHome, label: t('shell.overview'), words: 'dashboard bosh sahifa главная home' },
    { to: '/app/keys', Icon: IconKey, label: t('shell.keys'), words: 'api key kalit ключ token sk-sf' },
    { to: '/app/playground', Icon: IconZap, label: t('shell.playground'), badge: 'media', words: 'chat rasm video image песочница playground чат картинка' },
    { to: '/app/catalog', Icon: IconLayers, label: t('shell.catalog'), words: 'model narx price цена catalog katalog' },
    { to: '/app/status', Icon: IconSignal, label: tr('Kanal holati'), words: 'status uptime ishlayaptimi работает' },
  ]
  const account = [
    { to: '/app/usage', Icon: IconReceipt, label: t('shell.usage'), words: 'usage sarf chek receipt расход log' },
    !freeMode && { to: '/app/billing', Icon: IconWallet, label: t('shell.billing'), words: 'balans balance pul баланс payment tolov' },
    !freeMode && { to: '/app/referral', Icon: IconGift, label: t('shell.referral'), words: 'referral referal bonus' },
    { to: '/app/docs', Icon: IconBook, label: t('shell.docs'), words: 'docs hujjat sdk curl python' },
    !isAdmin && { to: '/app/support', Icon: IconHeadset, label: t('support.nav'), badge: 'support', words: 'support yordam help помощь' },
  ]
  const admin = [
    { to: '/app/admin', end: true, Icon: IconChart, label: t('shell.adminStats'), words: 'stats' },
    { to: '/app/admin/monitoring', Icon: IconActivity, label: t('shell.adminMonitoring'), words: 'monitoring' },
    { to: '/app/admin/usage', Icon: IconList, label: tr("So‘rovlar va tokenlar"), words: 'requests log' },
    { to: '/app/admin/instances', Icon: IconServer, label: t('shell.adminInstances'), words: 'server instance' },
    { to: '/app/admin/users', Icon: IconUsers, label: t('shell.adminUsers'), words: 'users' },
    { to: '/app/admin/logins', Icon: IconShield, label: tr("Kirish tarixi"), words: 'login security' },
    { to: '/app/admin/topups', Icon: IconInbox, label: t('shell.adminTopups'), badge: 'pending', words: 'topup payment' },
    { to: '/app/admin/support', Icon: IconChat, label: t('support.adminNav'), badge: 'support', words: 'support chat' },
    { to: '/app/admin/referrals', Icon: IconGift, label: t('shell.adminReferrals'), words: 'referral' },
    { to: '/app/admin/notifications', Icon: IconBell, label: t('shell.adminNotifications'), words: 'notifications' },
    { to: '/app/admin/models', Icon: IconGauge, label: t('shell.adminModels'), words: 'models prices' },
    { to: '/app/admin/settings', Icon: IconSettings, label: t('shell.adminSettings'), words: 'settings' },
  ]
  return [
    { key: 'main', items: main },
    { key: 'account', title: tr('Hisob va sarf'), items: account.filter(Boolean) },
    isAdmin && { key: 'admin', title: t('shell.admin'), items: admin },
  ].filter(Boolean)
}
