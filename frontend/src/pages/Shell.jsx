import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { useAuth, useSite } from '../auth.js'
import { useT } from '../i18n/index.jsx'
import { useTheme } from '../theme.js'
import { fmtSom } from '../format.js'
import RouteOutlet from '../components/RouteOutlet.jsx'
import { SITE_VERSION } from '../version.js'
import UserAvatar from '../components/Avatar.jsx'
import NotificationBell from '../components/NotificationBell.jsx'
import SupportAlerts from '../components/SupportAlerts.jsx'
import MediaAlerts from '../components/MediaAlerts.jsx'
import { useMediaActivity } from '../mediaActivity.js'
import { CurrencySwitch, LangSwitch, Logo, useLoad } from '../components/ui.jsx'
import SeasonToggle from '../components/SeasonToggle.jsx'
import CommandPalette, { SHORTCUT, useQuickSearch } from '../components/CommandPalette.jsx'
import { navGroups } from '../components/navGroups.jsx'
import { rolling } from '../components/Rolling.jsx'
import {
  IconChevronDown, IconChevronsLeft, IconChevronsRight, IconHome, IconLogout, IconMenu, IconMoon, IconSearch, IconSun,
  IconSunMoon, IconUser, IconWallet, IconX,
} from '../components/icons.jsx'

const RAIL_KEY = 'sf-rail'

function SideLink({ to, end, children, badge, icon, collapsed }) {
  useLocaleRefresh()
  return (
    <NavLink to={to} end={end} title={collapsed ? String(children) : undefined}
      className={({ isActive }) => `side-link ${isActive ? 'is-active' : ''}`}>
      {tr(icon)}
      <span className="side-link__text">{children}</span>
      {badge > 0 && <span className="side-badge">{tr(badge)}</span>}
    </NavLink>
  )
}

function ThemeIcon({ mode }) {
  if (mode === 'dark') return <IconMoon />
  if (mode === 'auto') return <IconSunMoon />
  return <IconSun />
}

/** Account menu in the top bar: profile, back to the site, sign out. */
function UserMenu({ user }) {
  useLocaleRefresh()
  const t = useT()
  const nav = useNavigate()
  const { logout } = useAuth()
  const [open, setOpen] = useState(false)
  const ref = useRef(null)
  const { pathname } = useLocation()
  useEffect(() => { setOpen(false) }, [pathname])
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    const onClick = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('keydown', onKey)
    document.addEventListener('mousedown', onClick)
    return () => { document.removeEventListener('keydown', onKey); document.removeEventListener('mousedown', onClick) }
  }, [open])
  const who = user.name || user.email
  return (
    <div className="umenu" ref={ref}>
      <button type="button" className="umenu-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <UserAvatar user={user} />
        <span className="umenu-who"><b>{tr(who)}</b><small>{tr(user.role === 'admin' ? t('shell.admin') : user.email)}</small></span>
        <IconChevronDown className="umenu-caret" width="14" height="14" />
      </button>
      {open && (
        <div className="umenu-pop" role="menu">
          <div className="umenu-head">
            <UserAvatar user={user} className="avatar avatar--lg" />
            <span className="umenu-head__t"><b>{tr(who)}</b><span>{tr(user.email)}</span></span>
          </div>
          <Link role="menuitem" to="/app/account"><IconUser /> {tr('Profil')}</Link>
          <Link role="menuitem" to="/"><IconHome /> {t('nav.home')}</Link>
          <button role="menuitem" type="button" onClick={async () => { await logout(); nav('/') }}>
            <IconLogout /> {t('shell.logout')}
          </button>
        </div>
      )}
    </div>
  )
}

export default function Shell() {
  useLocaleRefresh()
  const { user, freeMode } = useAuth()
  const site = useSite()
  const t = useT()
  const { mode, cycle } = useTheme()
  const [pending, setPending] = useState(0)
  const [support, setSupport] = useState(0)
  const [drawer, setDrawer] = useState(false)
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(RAIL_KEY) === 'mini' } catch { return false }
  })
  const isAdmin = user.role === 'admin'
  const { pathname } = useLocation()
  // Balance in the top bar; the summary is cheap and pages refresh it on their own too.
  const sum = useLoad(() => (freeMode ? Promise.resolve(null) : api.get('/portal/account/summary')), [freeMode], { refreshMs: 30_000 })

  useEffect(() => { setDrawer(false) }, [pathname])
  useEffect(() => {
    if (!drawer) return undefined
    const onKey = (e) => { if (e.key === 'Escape') setDrawer(false) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [drawer])
  useEffect(() => {
    try { localStorage.setItem(RAIL_KEY, collapsed ? 'mini' : 'full') } catch { /* private window */ }
  }, [collapsed])

  useEffect(() => {
    if (!isAdmin) return
    let alive = true
    const load = () => api.get('/portal/admin/topups?status=pending').then((r) => alive && setPending(r.pending)).catch(() => {})
    load()
    const id = setInterval(load, 60000)
    return () => { alive = false; clearInterval(id) }
  }, [isAdmin])

  const c = collapsed
  const s = sum.data
  const media = useMediaActivity()
  const themeLabel = t('theme.title', { mode: t(`theme.${mode}`) })
  const nav = useMemo(() => navGroups({ t, freeMode, isAdmin }), [t, freeMode, isAdmin])
  const badges = { media: media.unseen.length, support, pending }
  const [searching, setSearching] = useQuickSearch()

  return (
    <div className={`console ${c ? 'is-mini' : ''} ${drawer ? 'is-drawer' : ''}`}>
      <aside className="side" id="console-side" aria-label={t('shell.navLabel')}>
        <div className="side-brand">
          <Link to="/app" className="side-logo" title={tr(site.brand_name)}>
            <Logo size={34} />
            <span className="side-link__text">{tr(site.brand_name)}</span>
          </Link>
          <button type="button" className="side-close" aria-label={tr('Menyuni yopish')} onClick={() => setDrawer(false)}>
            <IconX width="18" height="18" />
          </button>
        </div>
        <nav className="side-nav">
          <button type="button" className="side-link side-search" onClick={() => setSearching(true)}>
            <IconSearch />
            <span className="side-link__text">{tr('Tezkor qidiruv')}</span>
          </button>
          {nav.map((g) => (
            <div className="side-group" key={g.key}>
              {g.title && <span className="side-group__t">{g.title}</span>}
              {g.items.map(({ to, end, Icon, label, badge }) => (
                <SideLink key={to} collapsed={c} to={to} end={end} badge={badges[badge]} icon={<Icon />}>{label}</SideLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="side-foot">
          <CurrencySwitch className="cur-switch--side" />
          <button type="button" className="side-link" onClick={cycle} title={tr(themeLabel)} aria-label={tr(themeLabel)}>
            <ThemeIcon mode={mode} />
            <span className="side-link__text">{t(`theme.${mode}`)}</span>
          </button>
          <button type="button" className="side-link side-collapse" onClick={() => setCollapsed((v) => !v)}
            aria-pressed={c} title={tr(c ? 'Menyuni yoyish' : 'Menyuni yig‘ish')} aria-label={tr(c ? 'Menyuni yoyish' : 'Menyuni yig‘ish')}>
            {c ? <IconChevronsRight /> : <IconChevronsLeft />}
            <span className="side-link__text">{tr('Menyuni yig‘ish')}</span>
          </button>
          <span className="site-version" title={t('footer.version')}>{SITE_VERSION}</span>
        </div>
      </aside>
      <div className="side-scrim" aria-hidden="true" onClick={() => setDrawer(false)} />

      <div className="console-body">
        <header className="ctop">
          <button type="button" className="ctop-burger" aria-controls="console-side" aria-expanded={drawer}
            aria-label={tr('Menyu')} onClick={() => setDrawer(true)}>
            <IconMenu />
          </button>
          <Link to="/app" className="ctop-brand" aria-label={tr(site.brand_name)}><Logo size={30} /></Link>
          <button type="button" className="ctop-search" onClick={() => setSearching(true)} aria-keyshortcuts="Meta+K Control+K"
            title={tr('Tezkor qidiruv')}>
            <IconSearch />
            <span>{tr('Qidirish')}</span>
            <kbd>{SHORTCUT}</kbd>
          </button>
          <div className="ctop-tools">
            {!freeMode && s && (
              <Link to="/app/billing" className="ctop-balance" title={tr('Hisobdagi mablag‘')}>
                <IconWallet /> <span>{rolling(fmtSom(s.balance))}</span>
              </Link>
            )}
            <CurrencySwitch className="cur-switch--top" />
            <LangSwitch />
            <SeasonToggle />
            <NotificationBell />
            <UserMenu user={user} />
          </div>
        </header>
        <main className="console-main"><RouteOutlet /></main>
        <SupportAlerts isAdmin={isAdmin} onCount={setSupport} />
        <MediaAlerts />
      </div>
      {searching && <CommandPalette nav={nav} onClose={() => setSearching(false)} />}
    </div>
  )
}
