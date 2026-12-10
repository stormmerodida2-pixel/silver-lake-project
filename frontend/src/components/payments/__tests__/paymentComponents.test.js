import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import MpesaWaiting from '../MpesaWaiting.vue'
import PayeeLine from '../PayeeLine.vue'
import PaymentSuccess from '../PaymentSuccess.vue'

describe('PayeeLine', () => {
  it('names the car owner and their bank when the booking pays them directly', () => {
    const wrapper = mount(PayeeLine, {
      props: {
        destination: {
          kind: 'bank',
          bank_name: 'Equity Bank',
          paybill_number: '247247',
          to_owner: true,
          owner_name: 'Emmanuel Otieno',
        },
      },
    })
    expect(wrapper.text()).toBe('Paid to Equity Bank · Emmanuel Otieno')
  })

  it('names SilverLake for its own account, and a Till by number', () => {
    const silverlake = mount(PayeeLine, {
      props: { destination: { kind: 'paybill', paybill_number: '600100', to_owner: false } },
    })
    expect(silverlake.text()).toBe('Paid to Paybill 600100 · SilverLake Car Rentals')
    const till = mount(PayeeLine, {
      props: { destination: { kind: 'till', till_number: '5551234', to_owner: true, owner_name: 'Lakeside' } },
    })
    expect(till.text()).toBe('Paid to Till 5551234 · Lakeside')
  })
})

describe('MpesaWaiting', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('counts down, then offers to send the prompt again', async () => {
    const wrapper = mount(MpesaWaiting, { props: { phoneLabel: '0712 ••• 678', amountLabel: 'KES 3,000' } })
    expect(wrapper.text()).toContain('0712 ••• 678')
    expect(wrapper.text()).toContain('60s')
    expect(wrapper.find('button').text()).not.toBe('Send again')
    await vi.advanceTimersByTimeAsync(60_000)
    const resend = wrapper.findAll('button').find((b) => b.text() === 'Send again')
    expect(resend).toBeTruthy()
    await resend.trigger('click')
    expect(wrapper.emitted('resend')).toHaveLength(1)
    expect(wrapper.text()).toContain('60s') // countdown restarted
  })

  it('always offers the pay-by-hand backup', async () => {
    const wrapper = mount(MpesaWaiting)
    await wrapper
      .findAll('button')
      .find((b) => b.text().includes('M-Pesa menu'))
      .trigger('click')
    expect(wrapper.emitted('manual')).toHaveLength(1)
  })
})

describe('PaymentSuccess', () => {
  it('shows the amount, receipt code and what happens next', () => {
    const wrapper = mount(PaymentSuccess, {
      props: {
        amountLabel: 'KES 3,000',
        receipt: 'TLK9RCPT01',
        nextSteps: 'Your driver will call you.',
        downloadHref: '/r.pdf',
      },
    })
    expect(wrapper.text()).toContain('KES 3,000 received')
    expect(wrapper.text()).toContain('TLK9RCPT01')
    expect(wrapper.text()).toContain('Your driver will call you.')
    expect(wrapper.find('a').attributes('href')).toBe('/r.pdf')
  })
})
