import { useEffect, useRef } from 'react'

const digits = (s) => Number(s.replace(/\D/g, '')) || 0
const isDigit = (c) => c >= '0' && c <= '9'

/**
 * A formatted number whose digits roll like a meter: only the digits that changed move, up
 * when the number grew and down when it fell. The old digit is a pseudo-element, so the text
 * of the page is always the real value (copying, search and screen readers see one number).
 * `still`: show the number as it is, while a slider is being dragged and it changes every frame.
 */
export default function Rolling({ value, still = false }) {
  const text = String(value)
  const shown = useRef('')
  const before = shown.current
  useEffect(() => { shown.current = text }, [text])
  const down = before && digits(text) < digits(before)
  if (still) return <span className="roll">{text}</span>
  const chars = [...text]
  return (
    <span className={down ? 'roll roll--down' : 'roll'}>
      {chars.map((c, i) => {
        // counted from the right, so units stay under units when the number gets longer
        const place = chars.length - 1 - i
        if (!isDigit(c)) return c
        const was = before[before.length - 1 - place] || ''
        return (
          <span key={`${place}:${c}`} className="roll__c" style={{ '--i': Math.min(place, 8) }}>
            <span data-was={isDigit(was) ? was : ''}>{c}</span>
          </span>
        )
      })}
    </span>
  )
}

/** Rolls a plain string that holds a number; anything else (elements, dashes, words) as it is. */
export const rolling = (value) => (typeof value === 'string' && /\d/.test(value) ? <Rolling value={value} /> : value)
