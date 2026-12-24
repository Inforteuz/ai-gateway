// How long the balance lasts at the current pace. No React here: tests/runway.test.mjs imports it.

export const GAUGE_DAYS = 30

/**
 * `daily`: [{date, cost}] oldest first, today last. The pace is the mean of the last seven
 * finished days: today is not over yet and would make every morning look cheap.
 * Returns {days, perDay}, or null when nothing was spent, so there is no pace to speak of.
 */
export function runway(balance, held, daily) {
  const week = (daily || []).slice(-8, -1)
  const perDay = week.reduce((s, d) => s + (d.cost || 0), 0) / (week.length || 1)
  if (!(perDay > 0)) return null
  return { perDay, days: Math.max(0, Math.floor((balance - (held || 0)) / perDay)) }
}

/** The gauge turns amber in the last week and red in the last three days. */
export const runwayLevel = (days) => (days <= 3 ? 'is-low' : days <= 7 ? 'is-warn' : '')
