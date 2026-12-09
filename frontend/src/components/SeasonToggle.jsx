import { useSyncExternalStore } from 'react'
import { useLang as useLocaleRefresh, useT } from '../i18n/index.jsx'
import { currentSeason, fxEnabled, setFxEnabled, subscribeFx } from '../season.js'
import { IconBlossom, IconLeaf, IconSnowflake, IconSun } from './icons.jsx'

const ICONS = { winter: IconSnowflake, spring: IconBlossom, summer: IconSun, autumn: IconLeaf }

/** Turns the season's falling layer (SeasonSky) on and off; the choice is remembered. */
export default function SeasonToggle() {
  useLocaleRefresh()
  const t = useT()
  const on = useSyncExternalStore(subscribeFx, fxEnabled, () => false)
  const season = currentSeason()
  const Icon = ICONS[season] || IconSnowflake
  const label = t(on ? 'season.on' : 'season.off', { effect: t(`season.fx.${season}`) })
  return (
    <button type="button" className={`theme-toggle season-toggle${on ? ' is-on' : ''}`}
      aria-pressed={on} title={label} aria-label={label} onClick={() => setFxEnabled(!on)}>
      <Icon width="18" height="18" />
    </button>
  )
}
