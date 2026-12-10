// The one place the company's payment details and which payment methods are live are defined -
// every customer- and driver-facing screen reads from here so they can never drift apart again
// (they once did: some screens said Paybill 400200, others a placeholder 400400). Keep in step
// with COMPANY_PAYBILL_* in settings/base.py, which the backend's own emails/errors use.

export const PAYBILL = Object.freeze({
  bank: 'Co-operative Bank of Kenya',
  number: '400200',
  account: '01101465587001',
})

// Temporary, easily-reversible: flip to true once real M-Pesa production credentials are in
// place. Nothing about the M-Pesa STK flow itself (push, callback, polling) is removed - it's
// just not offered to customers while this is false, in favor of paying the Paybill manually.
export const MPESA_ENABLED = false

// No card gateway is wired up yet (see BookingView's submitCardPayment) - while this is false
// the Card option isn't shown at all, rather than offered and then refused.
export const CARD_ENABLED = false

// What the manual Paybill option is called on screen. Most customers pay a Paybill through
// Lipa na M-Pesa, so "Bank Transfer" alone undersold it.
export const PAYBILL_METHOD_LABEL = 'M-Pesa Paybill / Bank'

export const PAYBILL_FALLBACK_TEXT = `Paybill ${PAYBILL.number} (Account No. ${PAYBILL.account})`
