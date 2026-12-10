# Payment Trust & Security Notes

This document explains a set of gaps found in how money moves through the app, and what was
fixed. It's written for anyone running the business, not just developers — if you're deciding
whether it's safe to go live, or reviewing what changed, start here.

## Why this matters

Two features let money-related state change *without* a real payment gateway confirming
anything happened: a driver recording a cash payment on the spot, and (before this fix) the
M-Pesa "payment succeeded" callback. Both are places where the system has to **trust** a claim
instead of verifying it — which is exactly where fraud gets in.

## What was found, and what was fixed

### 1. A driver could fabricate a cash payment to trigger their own payout

**The gap:** Recording a cash payment immediately marked it "successful" (there's no bank to
confirm cash against) and immediately queued the driver's *full trip payout* — before any admin
looked at it. A driver could claim a cash payment that never happened and get themselves queued
for a real payout with zero money actually collected.

**The fix:**
- Any payout that came from a cash payment is now flagged **"Needs Verification."** An admin
  must explicitly click **Verify** (Manage → Payouts) before **Mark Paid** becomes available.
  M-Pesa-confirmed payouts are unaffected — they can still be marked paid directly, since
  Safaricom's own confirmation is the verification.
- The customer is emailed the moment a cash payment is recorded on their booking — an
  independent check, since they didn't initiate it themselves. If they never actually paid,
  this is what tips them off to dispute it.

*Code:* `payments/services.py` (`declare_offline_payment`), `DriverPayout.needs_verification`
/ `is_verified` in `payments/models.py`, verify action in `core/views.py`.

### 2. The M-Pesa callback could be forged

**The gap:** Safaricom's payment-confirmation callback isn't signed or authenticated in any way —
it's just a POST to a URL we control. The `CheckoutRequestID` it's keyed on is also visible to
the customer's own browser when a payment starts. In theory, anyone with browser dev tools could
have replayed that ID to their own copy of the callback and marked their own booking "paid"
without ever sending real money.

**The fix:** The callback URL now requires a random secret path segment
(`MPESA_CALLBACK_SECRET` in `settings/.env`) that's never sent to the client. Without the correct secret,
the callback is rejected outright (404) — no payment gets touched.

*Code:* `payments/views.py` (`mpesa_callback`), `payments/mpesa.py`
(appends the secret automatically when starting a payment).

### 3. Payment amounts had no floor, and closed bookings could still receive payments

**The gap:** Both the M-Pesa and cash payment paths only checked that an amount wasn't *too
high* — nothing stopped a **zero or negative** amount from being recorded as a "successful"
payment once a booking's deposit was already paid, which would have quietly corrupted the
running total of what a customer had paid. Separately, neither path checked whether a booking
was already **cancelled or completed** — a driver could still record a cash payment (or a
customer could still trigger an M-Pesa prompt) against a booking that was already closed out.

**The fix:** Both payment paths now reject any amount that isn't strictly greater than zero, and
refuse to accept a payment against a booking that's already cancelled or completed.

*Code:* `payments/services.py` (`initiate_stk_push_payment`, `declare_offline_payment`),
`payments/serializers.py` (`min_value` on the amount fields).

### 4. A driver's payout was queued for the full trip value on a 30% deposit

**The gap:** A driver's payout is calculated on the *whole* trip value, but it was queued the
moment just the deposit (30%) landed and the booking confirmed — not once the trip was actually
paid in full. A customer who paid the deposit and then never paid the remaining balance would
still leave the business owing the driver their full cut, for money the business never actually
collected. On top of that, the admin Payouts page didn't show how much of the booking had
actually been paid, so there was no way to catch this by eye either.

**The fix:** Payout creation is now decoupled from booking confirmation. Confirming the booking
(pending → confirmed) still only needs the deposit, same as before - but the `DriverPayout` row
itself isn't created until the booking's `balance_due` reaches zero. Paying off the remaining
balance later (after the booking is already confirmed) now re-checks and creates the payout at
that point. The admin Payouts page also now shows each payout's booking total, amount paid, and
any balance still owed, as a second line of visibility regardless.

*Code:* `bookings/models.py` (`confirm_if_deposit_met`, `_ensure_driver_payout`),
`core/serializers.py` (`AdminDriverPayoutSerializer`), `AdminPayoutsView.vue`.

## Paying car owners directly (decided 2026-12-10)

Owners can now be paid directly (see `PLATFORM_OVERVIEW.md` §6): bookings on their cars pay their
own account, and SilverLake bills its platform fee afterwards. This reverses the earlier rule that
every payment goes through SilverLake's Paybill, and moves one risk onto the business: **the
platform fee now has to be collected from owners** rather than kept automatically. Safeguards:

- **Only superadmin-tier accounts can change where money goes** (an org's support staff can only
  view it), and every change is written to the activity log with the old and new destination.
- **Prompts never use an owner's own Daraja credentials** - always the platform's keys, so a
  partner can't point callbacks elsewhere or fake confirmations. The callback still lands on
  SilverLake, so bookings confirm exactly as before.
- **A booking's routing is fixed when it's created**, so money is never split between SilverLake
  and an owner for the same booking.
- **Monthly fee invoices** (`payments.platform_fees`) bill each owner automatically on the 1st,
  each trip exactly once, with reminders - and **an overdue owner's cars are hidden from the
  fleet** until they pay (a platform admin can override per invoice). Fee payments come back
  through the same secret-guarded M-Pesa callback as booking payments.

## What's still open (not fixed, flagging for a decision)

- Broader pre-launch items (real M-Pesa production credentials chief among them) are tracked
  separately in `PLATFORM_OVERVIEW.md` §16 and unaffected by this work.

**Since fixed, no longer open:**
- ~~Payment/booking links never expire~~ — `driver_token` (the driver trip-completion link) was
  removed entirely; trip actions now go through the driver's authenticated portal instead.
  `customer_token` (the no-login payment/dispute page) now expires `CUSTOMER_TOKEN_GRACE_PERIOD`
  (14 days) after the booking's `end_date` — see `Booking.customer_token_expires_at` and
  `payments.views._get_booking_by_token`.
- ~~No rate limiting on public endpoints~~ — every `token_*` view in `payments/views.py` is
  `ScopedRateThrottle`'d (`token-payment-view`, `mpesa-stk`, `payment-dispute` scopes).
- ~~No CI running the test suite automatically~~ — `.github/workflows/ci.yml` now runs the full
  suite and the frontend build on every push/PR.

## How this is tested

907 automated backend tests cover the whole app, including the booking/payment/payout logic
(`bookings/tests.py`, `payments/tests.py`, `core/tests.py`) at the center of every scenario described
above — wrong/missing callback secret, zero/negative amounts, payments against closed bookings,
and a payout not appearing until the booking is fully paid are all explicitly tested to behave
the way this document says they should.

Run them with:
```
python manage.py test
```
