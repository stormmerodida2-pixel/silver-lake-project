// Whether M-Pesa PIN prompts are switched on (Admin > M-Pesa (Daraja)) and which Paybill
// customers pay manually - read once per visit from /payment-config/ and shared by every page
// that takes a payment (BookingView, PayBookingView, the driver's payment collector). Until it
// loads, or if it fails, prompts count as off: the manual Paybill option always works.
import { computed, reactive } from 'vue'

import apiClient from '../api/client'
import { PAYBILL } from './paymentDetails'

const state = reactive({ loaded: false, mpesaPrompts: false, paybillNumber: '', paybillAccount: '' })
let request = null

export function loadPaymentConfig() {
  if (!request) {
    request = Promise.resolve()
      .then(() => apiClient.get('/payment-config/'))
      .then(({ data }) => {
        state.mpesaPrompts = Boolean(data.mpesa_prompts)
        state.paybillNumber = data.paybill_number || ''
        state.paybillAccount = data.paybill_account || ''
      })
      .catch(() => {
        request = null // try again on the next page that needs it
      })
      .finally(() => {
        state.loaded = true
      })
  }
  return request
}

export function usePaymentConfig() {
  loadPaymentConfig()
  const paybill = computed(() => ({
    ...PAYBILL,
    number: state.paybillNumber || PAYBILL.number,
    account: state.paybillAccount || PAYBILL.account,
  }))
  const paybillFallbackText = computed(() => `Paybill ${paybill.value.number} (Account No. ${paybill.value.account})`)
  return {
    config: state,
    mpesaEnabled: computed(() => state.mpesaPrompts),
    paybill,
    paybillFallbackText,
  }
}

// Only for tests: forget the cached response.
export function _resetPaymentConfig() {
  request = null
  Object.assign(state, { loaded: false, mpesaPrompts: false, paybillNumber: '', paybillAccount: '' })
}
