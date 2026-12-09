import { currentSeason } from '../season.js'

// What the season leaves on the hero receipt: a drift of snow on its top edge in
// winter, a sprig of apricot blossom in spring, two plane-tree leaves in autumn.
// Summer only warms the paper (CSS). Decoration only: hidden from screen readers.

function SnowDrift() {
  return (
    <svg className="season-ornament season-ornament--snow" viewBox="0 0 320 46" preserveAspectRatio="none" aria-hidden="true">
      <path className="snow-shade" d="M0 36C10 30 22 30 34 33C50 27 70 27 86 32C104 26 128 25 146 31C162 27 178 27 192 32C210 26 236 26 252 31C268 28 290 28 304 33C312 32 318 34 320 37V44H0Z" />
      <path className="snow-body" d="M0 34C4 22 18 17 34 21C46 11 70 9 86 17C100 7 128 5 146 15C160 9 178 9 190 17C206 7 236 7 252 16C266 11 290 11 302 19C310 17 318 23 320 31V37C314 41 308 37 302 40C294 44 286 37 276 40C266 43 258 37 246 39C236 41 228 36 216 39C204 42 194 36 182 38C170 40 160 36 148 39C136 42 126 36 114 38C102 41 92 36 80 39C68 42 58 36 46 38C34 41 24 36 14 39C8 41 3 38 0 37Z" />
      <path className="snow-shine" d="M38 20C52 13 68 12 80 17M150 13C162 9 176 10 186 15M256 15C270 12 286 13 296 18" />
    </svg>
  )
}

function Blossom({ x, y, r, turn = 0 }) {
  const petals = [0, 1, 2, 3, 4].map((i) => {
    const a = turn + (i * 72 - 90) * (Math.PI / 180)
    return <ellipse key={i} cx={x + Math.cos(a) * r * 0.62} cy={y + Math.sin(a) * r * 0.62} rx={r * 0.5} ry={r * 0.42}
      transform={`rotate(${(a * 180) / Math.PI + 90} ${x + Math.cos(a) * r * 0.62} ${y + Math.sin(a) * r * 0.62})`} />
  })
  return (
    <g className="blossom">
      <g className="blossom-petals">{petals}</g>
      <circle className="blossom-heart" cx={x} cy={y} r={r * 0.22} />
    </g>
  )
}

function ApricotSprig() {
  return (
    <svg className="season-ornament season-ornament--sprig" viewBox="0 0 130 96" aria-hidden="true">
      <path className="sprig-branch" d="M128 6C104 14 86 24 70 40C58 52 46 60 26 66M86 25C90 34 90 42 86 50M58 50C52 46 44 46 36 48" />
      <Blossom x={70} y={38} r={15} turn={0.2} />
      <Blossom x={36} y={56} r={12} turn={-0.3} />
      <Blossom x={98} y={20} r={11} turn={0.6} />
      <circle className="sprig-bud" cx={86} cy={52} r={4} />
      <circle className="sprig-bud" cx={22} cy={68} r={3.4} />
    </svg>
  )
}

function Leaf({ x, y, size, turn, tone }) {
  return (
    <g transform={`translate(${x} ${y}) rotate(${turn}) scale(${size / 24})`} className={`chinor chinor--${tone}`}>
      <path className="chinor-blade" d="M19.5 11 18.3 11.9 16.2 12.3 17.6 13.7 18 15.2 17.8 16.5 16.9 17.5 15.7 17.9 14.3 17.8 13 16.9 12 15.1 11 16.9 9.7 17.8 8.3 17.9 7.1 17.5 6.2 16.5 6 15.2 6.4 13.7 7.8 12.3 5.7 11.9 4.5 11 3.9 9.8 4 8.5 4.7 7.5 6 6.8 7.5 6.7 9.4 7.6 9.1 5.6 9.7 4.2 10.7 3.3 12 3 13.3 3.3 14.3 4.2 14.9 5.6 14.6 7.6 16.5 6.7 18 6.8 19.3 7.5 20 8.5 20.1 9.8 19.5 11Z" transform="translate(-12 -11)" />
      <path className="chinor-vein" d="M0 4V11M0 4V-7M0 3 6 -2M0 3-6-2M0 3.6 3.6 5.2M0 3.6-3.6 5.2" />
    </g>
  )
}

function PlaneLeaves() {
  return (
    <svg className="season-ornament season-ornament--leaves" viewBox="0 0 120 84" aria-hidden="true">
      <Leaf x={40} y={42} size={62} turn={-28} tone="amber" />
      <Leaf x={86} y={30} size={40} turn={34} tone="rust" />
    </svg>
  )
}

export default function SeasonOrnament() {
  const season = currentSeason()
  if (season === 'winter') return <SnowDrift />
  if (season === 'spring') return <ApricotSprig />
  if (season === 'autumn') return <PlaneLeaves />
  return null
}
