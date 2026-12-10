// Whether M-Pesa PIN prompts are switched on and SilverLake's own Paybill / account / bank - all
// entered by an admin in Admin > M-Pesa (Daraja), never hardcoded. Read once per visit from
// /payment-config/ and shared by every page that shows them (booking, pay page, footer, FAQ,
// terms, the driver's payment collector). Until it loads, or if it fails, prompts count as off.
import { computed, reactive } from 'vue'

import apiClient from '../api/client'

const state = reactive({ loaded: false, mpesaPrompts: false, paybillNumber: '', paybillAccount: '', bankName: '' })
let request = null

export function loadPaymentConfig() {
  if (!request) {
    request = Promise.resolve()
      .then(() => apiClient.get('/payment-config/'))
      .then(({ data }) => {
        state.mpesaPrompts = Boolean(data.mpesa_prompts)
        state.paybillNumber = data.paybill_number || ''
        state.paybillAccount = data.paybill_account || ''
        state.bankName = data.bank_name || ''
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
    bank: state.bankName,
    number: state.paybillNumber,
    account: state.paybillAccount,
  }))
  return {
    config: state,
    mpesaEnabled: computed(() => state.mpesaPrompts),
    paybill,
    // False until an admin has entered SilverLake's Paybill - pages then say so instead.
    paybillSet: computed(() => Boolean(state.paybillNumber)),
  }
}

// Only for tests: forget the cached response.
export function _resetPaymentConfig() {
  request = null
  Object.assign(state, { loaded: false, mpesaPrompts: false, paybillNumber: '', paybillAccount: '', bankName: '' })
}
