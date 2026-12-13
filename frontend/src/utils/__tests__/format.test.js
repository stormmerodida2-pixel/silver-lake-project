import { describe, expect, it } from 'vitest'

import { bookingRef } from '../bookingRef'
import { formatDateRange, ordinal } from '../format'

describe('ordinal', () => {
  it('formats the common cases', () => {
    expect(ordinal(1)).toBe('1st')
    expect(ordinal(2)).toBe('2nd')
    expect(ordinal(3)).toBe('3rd')
    expect(ordinal(4)).toBe('4th')
    expect(ordinal(10)).toBe('10th')
  })

  it('handles the 11-13 exceptions', () => {
    expect(ordinal(11)).toBe('11th')
    expect(ordinal(12)).toBe('12th')
    expect(ordinal(13)).toBe('13th')
  })

  it('handles the twenties correctly (21st, not 21th)', () => {
    expect(ordinal(21)).toBe('21st')
    expect(ordinal(22)).toBe('22nd')
    expect(ordinal(23)).toBe('23rd')
    expect(ordinal(100)).toBe('100th')
    expect(ordinal(111)).toBe('111th')
  })
})

describe('formatDateRange', () => {
  it('shows the year once for a trip within one year', () => {
    expect(formatDateRange('2027-10-19', '2027-10-22')).toBe('19 Oct – 22 Oct 2027')
  })
  it('shows both years when the trip crosses New Year', () => {
    expect(formatDateRange('2026-12-28', '2027-01-02')).toBe('28 Dec 2026 – 2 Jan 2027')
  })
  it('shows a one-day trip as a single date', () => {
    expect(formatDateRange('2027-03-05', '2027-03-05')).toBe('5 Mar 2027')
  })
  it('falls back to the raw values when they are not dates', () => {
    expect(formatDateRange('soon', '')).toBe('soon')
  })
})

describe('bookingRef', () => {
  it('pads to four digits with the SL- prefix', () => {
    expect(bookingRef(42)).toBe('SL-0042')
    expect(bookingRef(12345)).toBe('SL-12345')
    expect(bookingRef(null)).toBe('')
  })
})
