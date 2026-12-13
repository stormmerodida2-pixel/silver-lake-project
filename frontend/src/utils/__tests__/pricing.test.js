import { describe, expect, it } from 'vitest'

import { calculateCodeDiscount } from '../pricing'

describe('calculateCodeDiscount', () => {
  it('takes a fixed amount off', () => {
    expect(calculateCodeDiscount(15450, { discount_type: 'fixed', value: '500.00' })).toBe(500)
  })
  it('takes a percentage off, rounded to cents', () => {
    expect(calculateCodeDiscount(15450, { discount_type: 'percent', value: '10.00' })).toBe(1545)
    expect(calculateCodeDiscount(1234.5, { discount_type: 'percent', value: '7.5' })).toBe(92.59)
  })
  it('never takes off more than the subtotal', () => {
    expect(calculateCodeDiscount(300, { discount_type: 'fixed', value: '500' })).toBe(300)
  })
  it('is zero without a code or a subtotal', () => {
    expect(calculateCodeDiscount(1000, null)).toBe(0)
    expect(calculateCodeDiscount(0, { discount_type: 'fixed', value: '500' })).toBe(0)
  })
})
