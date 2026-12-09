import { translateText as tr, useLang as useLocaleRefresh } from '../i18n/index.jsx'
// The one icon set of the site: line icons on a 24x24 grid, `currentColor`,
// round caps and joins. Every icon carries the `ico` class; styles.css draws its
// stroke at the same on-screen width whatever size a context gives it, so a 14px
// icon in a pill and a 20px one in the sidebar look like one family.
// Size is set via CSS (`.side-link svg`, `.btn svg`, etc.). Do not inline new
// <svg> icons in components: add them here.

const base = {
  width: 20,
  height: 20,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round',
  strokeLinejoin: 'round',
  'aria-hidden': 'true',
}

const make = (path) => function Icon({ className, ...props }) {
  useLocaleRefresh()
  return <svg {...base} {...props} className={className ? `ico ${className}` : 'ico'}>{tr(path)}</svg>
}

export const IconHome = make(<><path d="M3 10.5 12 3l9 7.5" /><path d="M5.5 9.5V20h13V9.5" /><path d="M9.5 20v-5.5h5V20" /></>)
export const IconKey = make(<><circle cx="8" cy="14" r="4" /><path d="M11 11.5 20 3M17.5 5.5 20 8M15 8l2 2" /></>)
export const IconLayers = make(<><path d="M12 3 3 7.5l9 4.5 9-4.5L12 3Z" /><path d="m3 12.5 9 4.5 9-4.5" /><path d="m3 16.8 9 4.5 9-4.5" /></>)
export const IconChart = make(<><path d="M4 20V10M10 20V4M16 20v-7M22 20H2" /></>)
export const IconCard = make(<><rect x="2.5" y="5" width="19" height="14" rx="3" /><path d="M2.5 10h19" /></>)
export const IconDoc = make(<><path d="M6 3h8l4 4v14H6z" /><path d="M14 3v4h4" /><path d="M9 12h6M9 16h4" /></>)
export const IconZap = make(<path d="M13 2 4 13.5h6L11 22l9-11.5h-6L13 2Z" />)
export const IconShield = make(<><path d="M12 2.5 20 6v6c0 5-3.4 8.3-8 9.5C7.4 20.3 4 17 4 12V6l8-3.5Z" /><path d="m9 12 2 2 4-4" /></>)
export const IconBox = make(<><path d="M20.5 7.5 12 3 3.5 7.5v9L12 21l8.5-4.5v-9Z" /><path d="M3.5 7.5 12 12l8.5-4.5M12 12v9" /></>)
export const IconClock = make(<><circle cx="12" cy="12" r="9" /><path d="M12 7v5.2l3.2 2" /></>)
export const IconLink = make(<><path d="M10 13.5a4 4 0 0 0 5.7 0l2.8-2.8a4 4 0 0 0-5.7-5.7l-1.4 1.4" /><path d="M14 10.5a4 4 0 0 0-5.7 0l-2.8 2.8a4 4 0 0 0 5.7 5.7l1.4-1.4" /></>)
export const IconSearch = make(<><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></>)
export const IconPlus = make(<path d="M12 5v14M5 12h14" />)
export const IconCopy = make(<><rect x="9" y="9" width="12" height="12" rx="2.5" /><path d="M15 6.5V5.5A2.5 2.5 0 0 0 12.5 3H5.5A2.5 2.5 0 0 0 3 5.5v7A2.5 2.5 0 0 0 5.5 15h1" /></>)
export const IconArrowRight = make(<path d="M4 12h15m-6-6 6 6-6 6" />)
export const IconChevronRight = make(<path d="m9 5 7 7-7 7" />)
export const IconTrendUp = make(<path d="m5 15 5-5 3.5 3.5L19 7m0 0h-4.5M19 7v4.5" />)
export const IconTrendDown = make(<path d="m5 9 5 5 3.5-3.5L19 17m0 0h-4.5M19 17v-4.5" />)
export const IconCalendar = make(<><rect x="3.5" y="5" width="17" height="16" rx="3" /><path d="M3.5 10h17M8 3v4M16 3v4" /></>)
export const IconWallet = make(<><path d="M3 7.5A2.5 2.5 0 0 1 5.5 5H18v3" /><rect x="3" y="7.5" width="18" height="12.5" rx="3" /><circle cx="16.5" cy="14" r="1.2" fill="currentColor" stroke="none" /></>)
export const IconCoins = make(<><ellipse cx="12" cy="6.5" rx="7.5" ry="3.5" /><path d="M4.5 6.5v5c0 1.9 3.4 3.5 7.5 3.5s7.5-1.6 7.5-3.5v-5" /><path d="M4.5 11.5v5c0 1.9 3.4 3.5 7.5 3.5s7.5-1.6 7.5-3.5v-5" /></>)
export const IconUser = make(<><circle cx="12" cy="8" r="3.6" /><path d="M4.5 20c0-3.6 3.4-5.6 7.5-5.6s7.5 2 7.5 5.6" /></>)
export const IconUsers = make(<><circle cx="9.5" cy="8.5" r="3.4" /><path d="M3 20c0-3.4 3-5.3 6.5-5.3S16 16.6 16 20" /><path d="M16.5 5.6a3.4 3.4 0 0 1 0 6.6M18 14.9c2 .6 3.5 2.2 3.5 5.1" /></>)
export const IconSettings = make(<><circle cx="12" cy="12" r="3" /><path d="M19.4 14.5a1.6 1.6 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.6 1.6 0 0 0-2.7 1.1v.3a2 2 0 1 1-4 0v-.2a1.6 1.6 0 0 0-2.8-1.1l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.6 1.6 0 0 0-1.1-2.7h-.3a2 2 0 1 1 0-4h.2A1.6 1.6 0 0 0 4.6 7l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.6 1.6 0 0 0 2.7-1.1v-.3a2 2 0 1 1 4 0v.2a1.6 1.6 0 0 0 2.8 1.1l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.6 1.6 0 0 0 1.1 2.7h.3a2 2 0 1 1 0 4h-.2a1.6 1.6 0 0 0-1.5 1Z" /></>)
export const IconActivity = make(<path d="M3 12h4l2.5-7 5 14L17 12h4" />)
export const IconBook = make(<><path d="M4 4.5A2.5 2.5 0 0 1 6.5 2H20v16H6.5A2.5 2.5 0 0 0 4 20.5Z" /><path d="M4 20.5A2.5 2.5 0 0 1 6.5 18H20v4H6.5A2.5 2.5 0 0 1 4 19.5Z" /></>)
export const IconCode = make(<path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.5 5l-3 14" />)
export const IconChat = make(<path d="M20.5 12a7.5 7.5 0 0 1-10.9 6.7L4.5 20l1.3-5A7.5 7.5 0 1 1 20.5 12Z" />)
export const IconBulb = make(<><path d="M9 17h6M10 20.5h4" /><path d="M12 3a6 6 0 0 0-3.5 10.9c.6.5.9 1.1 1 1.8l.1.3h4.8l.1-.3c.1-.7.4-1.3 1-1.8A6 6 0 0 0 12 3Z" /></>)
export const IconSend = make(<><path d="m21 3-9.5 9.5" /><path d="M21 3 14.5 21 11 13 3 9.5 21 3Z" /></>)
export const IconHeadset = make(<><path d="M4 14v-2a8 8 0 0 1 16 0v2" /><path d="M20 14.5v2a3 3 0 0 1-3 3h-3" /><rect x="2" y="13" width="4" height="6" rx="1.8" /><rect x="18" y="13" width="4" height="6" rx="1.8" /></>)
export const IconSparkles = make(<><path d="m12 3 1.6 4.4L18 9l-4.4 1.6L12 15l-1.6-4.4L6 9l4.4-1.6L12 3Z" /><path d="M18.5 15.5 19.3 18l2.2.8-2.2.8-.8 2.4-.8-2.4-2.2-.8 2.2-.8.8-2.5Z" /></>)
export const IconDots = make(<><circle cx="5" cy="12" r="1.4" fill="currentColor" stroke="none" /><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" /><circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none" /></>)
export const IconLogout = make(<><path d="M14 4.5h4A1.5 1.5 0 0 1 19.5 6v12a1.5 1.5 0 0 1-1.5 1.5h-4" /><path d="M10 8.5 13.5 12 10 15.5M13.5 12H4" /></>)
export const IconCheck = make(<path d="m5 12.5 4.5 4.5L19 7" />)
export const IconPaperclip = make(<path d="m20.5 11.5-8.6 8.6a5.3 5.3 0 0 1-7.5-7.5l8.9-8.9a3.6 3.6 0 0 1 5.1 5.1l-8.6 8.6a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9" />)
export const IconRefresh = make(<><path d="M20 11.5A8 8 0 0 0 6.2 6.2L4 8.5" /><path d="M4 4v4.5h4.5" /><path d="M4 12.5a8 8 0 0 0 13.8 5.3L20 15.5" /><path d="M20 20v-4.5h-4.5" /></>)
export const IconSliders = make(<><path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1" /><circle cx="15" cy="6" r="2" /><circle cx="9" cy="12" r="2" /><circle cx="17" cy="18" r="2" /></>)
export const IconX = make(<path d="M6 6l12 12M18 6 6 18" />)
export const IconTrash = make(<><path d="M4 7h16M10 11v6M14 11v6" /><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12" /><path d="M9 7V4.5A1.5 1.5 0 0 1 10.5 3h3A1.5 1.5 0 0 1 15 4.5V7" /></>)
export const IconExpand = make(<path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7" />)
export const IconImage = make(<><rect x="3" y="4" width="18" height="16" rx="3" /><circle cx="9" cy="10" r="1.8" /><path d="m21 16-5-5-9 9" /></>)
export const IconVideo = make(<><rect x="2.5" y="5.5" width="13" height="13" rx="3" /><path d="m15.5 10.5 6-3.5v10l-6-3.5" /></>)
export const IconGlobe = make(<><circle cx="12" cy="12" r="9" /><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3Z" /></>)
export const IconArrowLeft = make(<path d="M20 12H5m6-6-6 6 6 6" />)
export const IconChevronDown = make(<path d="m6 9 6 6 6-6" />)
export const IconChevronsLeft = make(<path d="m17 6-6 6 6 6M11 6l-6 6 6 6" />)
export const IconChevronsRight = make(<path d="m7 6 6 6-6 6M13 6l6 6-6 6" />)
export const IconMenu = make(<path d="M4 7h16M4 12h16M4 17h16" />)
// Seasons (components/SeasonToggle.jsx): snow, apricot blossom, plane-tree leaf; summer uses IconSun
export const IconSnowflake = make(<><path d="M12 21.5 12 2.5M3.8 16.8 20.2 7.3M3.8 7.3 20.2 16.8" /><path d="M14.3 6.4 12 5.8 9.7 6.4M18 11.2 17.4 8.9 15.7 7.2M15.7 16.8 17.4 15.1 18 12.8M9.7 17.6 12 18.2 14.3 17.6M6 12.8 6.6 15.1 8.3 16.8M8.3 7.2 6.6 8.9 6 11.2" /></>)
export const IconBlossom = make(<><path d="M12 9.6C15.4 7.6 14.2 3 12 2.8C9.8 3 8.6 7.6 12 9.6ZM14.3 11.3C17.2 13.9 21.2 11.3 20.7 9.2C19.9 7.1 15.1 7.4 14.3 11.3ZM13.4 13.9C11.8 17.6 15.5 20.6 17.4 19.4C19.1 18 17.3 13.6 13.4 13.9ZM10.6 13.9C6.7 13.6 4.9 18 6.6 19.4C8.5 20.6 12.2 17.6 10.6 13.9ZM9.7 11.3C8.9 7.4 4.1 7.1 3.3 9.2C2.8 11.3 6.8 13.9 9.7 11.3Z" /></>)
export const IconLeaf = make(<><path d="M19.5 11 18.3 11.9 16.2 12.3 17.6 13.7 18 15.2 17.8 16.5 16.9 17.5 15.7 17.9 14.3 17.8 13 16.9 12 15.1 11 16.9 9.7 17.8 8.3 17.9 7.1 17.5 6.2 16.5 6 15.2 6.4 13.7 7.8 12.3 5.7 11.9 4.5 11 3.9 9.8 4 8.5 4.7 7.5 6 6.8 7.5 6.7 9.4 7.6 9.1 5.6 9.7 4.2 10.7 3.3 12 3 13.3 3.3 14.3 4.2 14.9 5.6 14.6 7.6 16.5 6.7 18 6.8 19.3 7.5 20 8.5 20.1 9.8 19.5 11Z" /><path d="M12 15.4V22" /></>)
export const IconSun = make(<><circle cx="12" cy="12" r="4" /><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4" /></>)
export const IconMoon = make(<path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5a8.5 8.5 0 1 0 10.7 10.7Z" />)
export const IconSunMoon = make(<><path d="M12 3a9 9 0 1 0 9 9" /><path d="M12 8a4 4 0 1 0 4 4" /><path d="M16 3.5v1.5M19.5 5l-1 1M21 8.5h-1.5" /></>)
export const IconEye = make(<><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" /><circle cx="12" cy="12" r="3" /></>)
export const IconEyeOff = make(<><path d="M10.6 5.6A9.6 9.6 0 0 1 12 5.5c6 0 9.5 6.5 9.5 6.5a16 16 0 0 1-2.2 2.9M6.5 6.6C3.9 8.3 2.5 12 2.5 12S6 18.5 12 18.5c1.9 0 3.5-.6 4.9-1.5" /><path d="M9.9 9.9a3 3 0 0 0 4.2 4.2M3 3l18 18" /></>)
export const IconMail = make(<><rect x="3" y="5" width="18" height="14" rx="3" /><path d="m3.5 7 8.5 6 8.5-6" /></>)
export const IconLock = make(<><rect x="4.5" y="10" width="15" height="10.5" rx="3" /><path d="M8 10V7.5a4 4 0 1 1 8 0V10" /></>)
export const IconReceipt = make(<><path d="M5.5 3h13v18l-2.6-1.6L13.3 21 12 20.2 10.7 21l-2.6-1.6L5.5 21Z" /><path d="M9 8h6M9 12h6M9 16h3.5" /></>)
export const IconGift = make(<><rect x="3.5" y="8" width="17" height="4" rx="1" /><path d="M5 12v8h14v-8M12 8v12" /><path d="M12 8S10.8 3.5 8.3 3.5a2.2 2.2 0 0 0 0 4.5H12Zm0 0s1.2-4.5 3.7-4.5a2.2 2.2 0 0 1 0 4.5H12Z" /></>)
export const IconServer = make(<><rect x="3.5" y="4" width="17" height="7" rx="2" /><rect x="3.5" y="13" width="17" height="7" rx="2" /><circle cx="7" cy="7.5" r="1.1" fill="currentColor" stroke="none" /><circle cx="7" cy="16.5" r="1.1" fill="currentColor" stroke="none" /><path d="M11 7.5h6M11 16.5h6" /></>)
export const IconInbox = make(<><path d="M3.5 13.5 6 5h12l2.5 8.5V19a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 19Z" /><path d="M3.5 13.5H8l1.5 2.5h5l1.5-2.5h4.5" /></>)
export const IconGauge = make(<><path d="M4.2 17.5a9 9 0 1 1 15.6 0" /><path d="m12 13.5 4-5" /><circle cx="12" cy="14" r="1.6" /></>)
export const IconSignal = make(<><circle cx="12" cy="12" r="2" /><path d="M8.2 15.8a5.4 5.4 0 0 1 0-7.6M15.8 8.2a5.4 5.4 0 0 1 0 7.6M5.2 18.8a9.6 9.6 0 0 1 0-13.6M18.8 5.2a9.6 9.6 0 0 1 0 13.6" /></>)
export const IconList = make(<><path d="M9 6h11M9 12h11M9 18h11" /><circle cx="4.5" cy="6" r="1.1" fill="currentColor" stroke="none" /><circle cx="4.5" cy="12" r="1.1" fill="currentColor" stroke="none" /><circle cx="4.5" cy="18" r="1.1" fill="currentColor" stroke="none" /></>)
export const IconCpu = make(<><rect x="6" y="6" width="12" height="12" rx="2.5" /><rect x="9.5" y="9.5" width="5" height="5" rx="1" /><path d="M9.5 2.5V6M14.5 2.5V6M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5" /></>)
export const IconTerminal = make(<><rect x="3" y="4" width="18" height="16" rx="3" /><path d="m7.5 9.5 3 2.5-3 2.5M13 15h3.5" /></>)
export const IconRocket = make(<><path d="M5.5 15c-1.6 1.7-2 5.5-2 5.5s3.8-.4 5.5-2" /><path d="M9 15 7 13c1-5.6 5.3-9.4 13.5-9.5C20.4 11.7 16.6 16 11 17Z" /><circle cx="14.5" cy="9.5" r="1.6" /></>)
export const IconStream = make(<path d="M3.5 7h17M5.5 12h13M8 17h8" />)
export const IconInfo = make(<><circle cx="12" cy="12" r="9" /><path d="M12 11v5.5" /><circle cx="12" cy="7.8" r="1.1" fill="currentColor" stroke="none" /></>)
export const IconAlert = make(<><path d="M10.3 4.2 2.9 17.5A2 2 0 0 0 4.6 20.5h14.8a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0Z" /><path d="M12 9.5v4.5" /><circle cx="12" cy="17.2" r="1.1" fill="currentColor" stroke="none" /></>)
export const IconBell = make(<><path d="M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15l1.5-2Z" /><path d="M10 21h4" /></>)
export const IconTelegram = make(<><path d="M21.2 4.3 3.1 11.3c-.8.3-.8 1.4 0 1.7l4.4 1.5 1.7 5.3c.2.7 1.1.9 1.6.4l2.5-2.4 4.5 3.3c.6.4 1.5.1 1.6-.6L22.6 5.5c.2-.8-.6-1.5-1.4-1.2Z" /><path d="m7.5 14.5 9.8-6.8-7.2 7.9" /></>)
