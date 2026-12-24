// The price calculator's arithmetic. No React here: tests/calc.test.mjs imports it.

export const DAYS = 30

/** Ranges run over several orders of magnitude, so the sliders are logarithmic: 0..100 on the
 *  track is min..max, equal steps multiply. */
export function toValue(pos, [min, max]) {
  const v = min * (max / min) ** (pos / 100)
  // two significant digits: 1 237 requests a day is no more true than 1 200
  const step = 10 ** Math.max(0, Math.floor(Math.log10(v)) - 1)
  return Math.min(max, Math.max(min, Math.round(v / step) * step))
}
export const toPos = (value, [min, max]) => (Math.log(value / min) / Math.log(max / min)) * 100

/** A month of work in micro-som. Prices are micro-som per 1M tokens, as in the catalog. */
export function monthly({ perDay, tokensIn, tokensOut }, { priceIn, priceOut }) {
  const requests = perDay * DAYS
  const costIn = (requests * tokensIn * priceIn) / 1_000_000
  const costOut = (requests * tokensOut * priceOut) / 1_000_000
  const total = costIn + costOut
  return { requests, inTokens: requests * tokensIn, outTokens: requests * tokensOut, costIn, costOut, total, each: total / requests }
}
