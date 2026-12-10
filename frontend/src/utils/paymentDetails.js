// Which payment methods are offered, and what the manual Paybill option is called. SilverLake's own
// Paybill/account/bank are NOT here - an admin enters them in Admin > M-Pesa (Daraja) and pages
// read them through utils/paymentConfig.js, as is whether M-Pesa prompts are switched on.

// No card gateway is wired up yet (see BookingView's submitCardPayment) - while this is false
// the Card option isn't shown at all, rather than offered and then refused.
export const CARD_ENABLED = false

// What the manual Paybill option is called on screen. Most customers pay a Paybill through
// Lipa na M-Pesa, so "Bank Transfer" alone undersold it.
export const PAYBILL_METHOD_LABEL = 'M-Pesa Paybill / Bank'
