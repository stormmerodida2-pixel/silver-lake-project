// The one place the company's payment details and which payment methods are live are defined -
// every customer- and driver-facing screen reads from here so they can never drift apart again
// (they once did: some screens said Paybill 400200, others a placeholder 400400). Keep in step
// with COMPANY_PAYBILL_* in settings/base.py, which the backend's own emails/errors use.

export const PAYBILL = Object.freeze({
  bank: 'Co-operative Bank of Kenya',
  number: '400200',
  account: '01101465587001',
})

// Whether M-Pesa PIN prompts are offered is no longer a constant here: a superadmin switches
// them on in Admin > M-Pesa (Daraja), and pages read it through utils/paymentConfig.js.

// No card gateway is wired up yet (see BookingView's submitCardPayment) - while this is false
// the Card option isn't shown at all, rather than offered and then refused.
export const CARD_ENABLED = false

// What the manual Paybill option is called on screen. Most customers pay a Paybill through
// Lipa na M-Pesa, so "Bank Transfer" alone undersold it.
export const PAYBILL_METHOD_LABEL = 'M-Pesa Paybill / Bank'
