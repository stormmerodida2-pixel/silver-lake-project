# SilverLake Car Rentals — Platform Overview

*As of 2026-07-21.* This document is a complete walkthrough of what's actually built, end to end —
from a customer creating an account through to a driver getting paid. It's written for anyone
running the business, not just developers. Where something is still incomplete or needs a
decision before launch, it's called out explicitly rather than glossed over.

---

## 1. Accounts & Authentication

- **One login system for everyone.** Customers, driver-partners, and staff all log into the same
  account system — what they can see and do afterward depends on their role (below), not a
  separate login page.
- **Sign-up requires email activation.** A new customer registers with name, email, phone, and
  password; the account starts inactive and an activation email (via Gmail SMTP) has to be
  clicked before they can log in. This keeps out throwaway/fake emails.
- **Password reset** is self-service (forgot password → email link → set new password), and a
  logged-in user can change their password directly from their account.
- **A "My Profile" page** lets a customer update their own name and phone number. Email is
  deliberately not editable there — it doubles as the login username, and changing it has no
  re-verification flow yet, so that stays a "contact us" request for now.
- **Profile photo.** A customer can upload (and remove) a profile photo from the same page —
  separate upload/remove endpoints from the name/phone save, so removing a photo is an explicit
  action rather than something that could happen by accident via a blank form field. Shows as a
  small circular avatar next to "Hi, {name}" in the site header once set; falls back to your
  initials when there's no photo.
- **JWT-based sessions.** Logging in issues a short-lived access token (15 min) plus a
  longer-lived refresh token (14 days); the frontend silently refreshes in the background, so
  the short lifetime costs nothing in usability.
- **Logging out, changing your password, or resetting a forgotten one actually revokes the
  session server-side** — not just clearing the browser's local storage. A token that's been
  copied or stolen stops working the moment any of those three things happen, instead of quietly
  continuing to work for up to 14 days regardless.
- **Driver-partner accounts are created for you.** A driver never signs up directly — once their
  application is approved, the system creates their login automatically and emails them an
  invite (see §4).
- **Your role stays in sync.** The browser refreshes your profile (name, staff/driver status)
  the moment you navigate back to the main site from the driver portal — so if your driver
  application gets approved while you're still logged in, you don't need to log out and back in
  to see the change take effect.
- **Two-factor authentication (staff/admin accounts only, opt-in).** From Profile → Security, a
  staff or superadmin account can turn on email-based 2FA: once enabled, logging in requires a
  6-digit code emailed after the password check, valid for 10 minutes and capped at 5 wrong
  guesses before it's dead. Deliberately staff-only (that's where the real risk sits — money
  movement, user management), not every customer account, and reuses the same Gmail SMTP already
  configured for the app rather than needing a new external service or an authenticator app.
  Disabling it back off requires re-entering your current password.
- **Phone numbers are validated, not just collected.** Every phone field in the app (customer
  registration/profile, driver applications, admin-created drivers/customers/fleet partners,
  walk-in and government-contract bookings) enforces the real Kenyan mobile shape — `254`
  followed by `7` or `1`, then 8 digits — both client-side (the shared phone input component) and
  server-side. Registration's phone number has always been mandatory; it now also has to
  actually look like a real number, not just be non-blank.

## 2. Roles

| Role | Who | What they can do |
|---|---|---|
| **Customer** | Anyone who registers | Browse the fleet, book a trip, pay, view their own bookings, leave a review after a completed trip |
| **Driver-partner** | Approved via the "Become a Driver" flow | Everything a customer can do, plus: submit their own vehicle(s) for approval, mark themselves away/available, log walk-up bookings and cash payments for their own vehicle, see their own payout history |
| **Support Staff** (`is_staff`) | Internal team | Day-to-day admin: view users/bookings/payments, moderate reviews, approve driver applications & vehicle submissions, suspend/activate accounts |
| **Super Admin** (`is_superuser`) | Owner/seniogr staff | Everything Support Staff can do, **plus** anything that moves money or changes fleet composition: create/edit/delete users, create/edit/delete vehicles, verify & pay out driver payouts, issue refunds, permanently delete reviews |
| **Org Staff** (`is_staff`, scoped to a `FleetPartner`) | A registered partner company's team | Same tier as Support Staff, but every list/detail is filtered down to just their own organization's vehicles/bookings/payments - they never see SilverLake's own data or another partner's |
| **Org Admin** (`is_superuser`, scoped to a `FleetPartner`) | A registered partner company's admin | Same tier as Super Admin, scoped the same way as Org Staff - full control of their own organization (fleet, bookings, payouts, refunds) plus inviting their own org's staff, but can never touch another organization's data, SilverLake's own platform-only resources (registering partners, shared fleet-type taxonomy, SilverLake's own driver-onboarding pipeline, the Activity Log), or literally everyone's data the way a real SilverLake superadmin can |

The split exists so day-to-day operations don't require the same access as financial actions.
Every action in the second column that touches money or someone's access level is now recorded
in an **Activity Log** admin staff can review (who did what, and when — see §10).

**How org scoping actually works:** `is_staff`/`is_superuser` keep meaning exactly what they mean
for SilverLake's own team - the difference is *whose* data those tiers apply to. A
`core.StaffOrganization` row (one-to-one on the user, pointing at a `FleetPartner`) marks an
account as organization-scoped; its absence means a genuine, unrestricted SilverLake account. This
mirrors how `accounts.CustomerProfile` already adds fields to Django's built-in `User` without
subclassing it. Every admin endpoint that touches fleet/booking/payment/payout/refund data filters
its queryset down to the requester's own organization when one is set (see
`core.permissions.get_user_organization` and `IsPlatformStaff`/`IsPlatformSuperAdmin` for the
handful of endpoints - Fleet Partners, fleet-type taxonomy mutation, driver applications, vehicle
submissions, the Activity Log - that stay SilverLake-only regardless of tier).

## 3. The Fleet

- Vehicles are either **self-drive**, **with-driver**, or both, set per vehicle.
- **Fleet types** (e.g. "Executive SUV") are admin-managed records, not a fixed list in code —
  superadmins add/edit/remove them from **Admin → Fleet Types**. Every vehicle, driver-submitted
  car, and "Become a Driver" application picks its category from this same list. A fleet type
  still assigned to any vehicle, submission, or application can't be deleted (blocked, not
  silently orphaned) — rename or leave it in place instead. It can be **deactivated** instead,
  which stops it being offered on the public fleet filter or any driver/application form
  without touching vehicles that already use it (still fully visible in the admin dashboard).
- Each vehicle tracks **insurance and inspection expiry dates**. If either lapses, the vehicle
  automatically disappears from what customers see — no manual step required, so an expired
  vehicle can't accidentally keep taking bookings.
- **Live location tracking**: while a trip is currently active (confirmed/ongoing, today within
  the booking's date range), the assigned driver can tap "Share My Location" in the Driver
  Portal, which reports their browser's GPS position (via the Geolocation API) every 30 seconds.
  Only the vehicle's latest fix is kept, not a history — admins see it on **Admin → Fleet Map**
  (Leaflet + OpenStreetMap, no API key needed), with a "live" vs "last seen X ago" distinction.
  This is browser-based, not dedicated GPS hardware, so it only works while the driver has the
  portal tab open — there's no background/always-on tracking.
- **Service history**: a running log of maintenance/service events per vehicle (date + notes),
  not just a single "last serviced" field — so nothing gets overwritten and admins can see
  everything ever logged. A driver-partner logs one for their own vehicle from the Driver
  Portal; admins can log one for any vehicle (needed for company-owned fleet cars, which have
  no owning driver to log it themselves) from the Fleet page's edit modal. There's no
  mileage/odometer tracking anywhere in the app, so **service due** is purely time-based: a
  vehicle is flagged once it's been 90 days since its last logged service (or since it went
  live, if it's never been serviced at all) — visible as a "Service Due" stat on the admin
  dashboard, a badge on the Fleet page and its edit modal, and a badge on the driver's own
  vehicle card in the Driver Portal, so both staff and the owning driver see it.
- A vehicle also disappears from public listings while its assigned driver has marked themselves
  **away**, or if that driver has been suspended (see §4) — the fleet listing always reflects who's
  actually available right now.
- Availability for a given date range is computed live from existing bookings — a vehicle already
  booked for part of a date range simply won't show as available for it.
- **Vehicle condition reports** — at pickup and/or return, whoever's handling the handover
  (the assigned driver from their portal, or admin staff directly for a self-drive/company-owned
  booking with nobody else present) can log the vehicle's mileage, fuel level, notes, and photos.
  Both entry points share the same underlying create logic, so a pickup and return report on the
  same booking are always recorded the same way regardless of who logged them. Purely a paper
  trail for later disputes ("it already had that scratch") — logging one never blocks or delays
  a status change.

## 4. Becoming a Driver-Partner

This is the platform's main growth lever beyond buying more vehicles directly (see the separate
business-model pitch for the economics).

1. Anyone can apply publicly via "Become a Driver," describing their vehicle and experience.
2. Staff review the application (approve/reject, with notes) from the admin Drivers page.
3. **Approving an application creates a live `Driver` record and a login account for them in one
   step**, and emails them a portal invite.
4. From their own **Driver Dashboard**, a driver can:
   - Submit vehicle(s) of their own for approval (minimum 2 photos + logbook document required;
     staff approve/reject before it goes live)
   - Mark themselves **away** with a reason (visible only to admin — customers just see the
     vehicle disappear) and mark themselves available again
   - Create a booking directly for a walk-up client who booked in person, with no login required
     from the customer - **confirmed immediately, with no upfront deposit required** (unlike an
     online booking, which stays Pending until a 30% deposit lands): the client is standing right
     there with the driver, so there's no remote-trust problem to solve. In practice this means
     the trip can start with nothing paid yet, and full payment is typically only collected once
     it's over - trip completion already requires the *full* balance regardless of how a booking
     was created, so nothing else about the payment/payout/completion flow needed to change.
     `total_amount` is fixed at booking time (`price_per_day × booked days`) and never
     recalculated from the trip's actual duration - a customer who books 10 days but returns the
     vehicle on day 9 still owes the full 10, the same way most car rentals work: the vehicle was
     held and unavailable to anyone else for the full reserved period regardless of when it's
     actually handed back
   - **Declare a payment** for one of their own bookings on the client's behalf - the client picks
     cash, card, or M-Pesa and states the exact amount; cash/card then need the driver to
     separately **confirm** they actually received it (the amount is locked in at declaration,
     never re-typed at confirmation), while M-Pesa fires a real STK Push immediately
   - View their own payout history
   - See every booking an online customer has placed against them, and **approve** a new one to
     acknowledge they've seen it — this is informational only, it doesn't block or delay the
     booking itself, which still confirms on the customer's deposit either way. Acknowledging
     has a deadline: **1 hour** for a same-day pickup, **2 hours** for anything booked further
     ahead (measured from when the booking was placed, not the pickup date). If it passes with
     no acknowledgment - and the driver hasn't already started the trip regardless - staff get a
     one-time email/notification to step in directly (call the driver, or reassign); there's no
     automatic reassignment. A walk-in booking is exempt entirely, since it's auto-acknowledged
     at creation (the driver already knows about their own walk-up booking). The Driver Portal
     itself shows this deadline live on every not-yet-acknowledged booking - "Acknowledge within
     47m" ticking down, turning red ("Overdue by...") once it passes - so a driver sees the
     urgency well before staff would ever need to step in
   - Mark a fully-paid trip **complete** once it's done, which sends the customer their
     review-invite email — previously the only way to do this was an admin manually changing
     the booking's status
5. The driver is **emailed the moment an online customer books them** — not only once the
   deposit is paid — so they find out as early as possible and can plan around it. A driver's
   own walk-up bookings skip this (they already know, having just created it themselves).
6. Staff can **suspend** a driver (with a reason, which emails the driver) — this hides all of
   their vehicles immediately, same as marking away. A suspended driver sees "Currently
   Suspended" on the site instead of the normal driver CTA; an active driver sees a link to their
   dashboard in the main nav instead.

## 5. Booking a Trip

- A customer picks a vehicle, dates, and (if the vehicle allows it) whether they're driving
  themselves or want a driver. Self-drive requires uploading a driving license and ID/passport
  document at booking time. There's no separate "pick a driver" step — booking "with driver" on
  a vehicle that has one automatically assigns that vehicle's own driver.
- **Loyalty tiers give repeat customers an automatic discount — no code needed.** A customer's
  tier (Bronze/Silver/Gold/Platinum, admin-configurable) is derived live from their own lifetime
  **completed** trip count, never stored on the account itself, so raising or lowering a tier's
  threshold immediately reflects everyone's real standing rather than needing a backfill. Applied
  automatically to every booking once a customer reaches a tier with a nonzero discount, stacking
  *on top of* a discount code if they also used one (code applied first, loyalty discount computed
  off the already-discounted total) — never instead of one.
- **A government/institutional contract booking** (Admin → Bookings → "+ Contract Booking") is
  confirmed immediately with no upfront deposit, since payment is settled later via invoice rather
  than at booking time — functionally unchanged from when this was labeled "Government Booking";
  only the customer-facing wording changed, since it also covers any B2B/institutional client
  with negotiated invoice terms, not just literal government departments.
- **Self-drive costs 3% more than the same vehicle's with-driver rate** — the customer is
  driving SilverLake's own vehicle themselves, carrying more risk/liability than a trip with a
  driver at the wheel. Applied to the whole booked total (not per day), rounded to the nearest
  cent; the public booking page shows it as its own line item so the price preview always
  matches what's actually charged.
- **New bookings can't start in the past** — this is checked at creation only, so an existing
  booking that's simply sat pending for a while is never retroactively invalidated by an
  unrelated edit.
- Overlapping bookings for the same vehicle (or the same driver) are rejected outright. **Two
  requests for the same vehicle arriving at the same moment can't both slip through this check**
  either — creating a booking locks the vehicle row for the rest of that request (a real write,
  since `select_for_update()` is a no-op on SQLite), so a second concurrent request has to wait
  for the first to actually finish before its own conflict check runs. If it can't get the lock
  in time it gets a clean `409` asking the customer to retry, rather than a crash or a silent
  double-booking.
- A booking starts **Pending**, and moves to **Confirmed** automatically once a **30% deposit**
  is paid.
- **Starting/ending a trip is a driver-confirmed fact, not inferred from payment or dates.**
  Money and physical trip status are deliberately kept separate — the balance is due "on or
  before pickup," so it can clear well before the trip even starts, which means "fully paid"
  can never safely mean "trip is over" on its own. From the Driver Portal:
  - **Start Trip** (only from Confirmed) flips the booking to **Ongoing** and stamps
    `trip_started_at`.
  - **End Trip** stamps `trip_ended_at`. If the booking happens to already be fully paid at that
    point, it completes immediately; otherwise it stays open, showing "awaiting final payment,"
    until the remaining balance clears — at which point it auto-completes, since a human already
    confirmed the car is physically back. This is the *only* case a payment is allowed to
    auto-complete a booking.
  - **A cash-paid trip additionally waits for the driver's Paybill deposit before it can
    complete**, even once `balance_due` reaches zero (see §6/§7 — the client has genuinely paid,
    but "Completed" also means the whole affair is settled, so it holds off until the driver
    hands that cash over to SilverLake too, not just the client's word that they paid). The
    Driver Portal shows this distinctly from an unpaid balance ("fully paid - deposit the cash
    you collected to complete this trip") and logging the deposit (amount + M-Pesa reference,
    same as the existing cash-to-Paybill flow) completes the trip immediately if that deposit
    was the only thing still holding it back.
  - A **Complete Trip** button remains as a direct manual override (still blocked if there's an
    outstanding balance, or if any cash on the booking is still undeposited) for drivers who skip
    the explicit Start/End steps — it stamps `trip_ended_at` too, so the record stays consistent
    either way.
  - The admin dashboard's own status dropdown routes through these same methods (rather than
    assigning status directly), so an admin-driven Ongoing/Completed/Cancelled transition leaves
    the same trail a driver-driven one would — including a hard block on skipping straight from
    Pending to Ongoing or Completed.
  - Bookings past their scheduled end date but still open (nobody confirmed start/end, or it
    ended but is unpaid) are flagged **Needs Attention** on the admin Bookings page and dashboard
    — a nudge, never auto-resolved.
- Once completed, the customer can leave a **review** of the driver/trip (one per booking).
- A customer (or staff) can **cancel** a booking any time before it's completed. Cancelling a
  booking that already had money paid against it automatically creates a **Refund** record for
  admin to action (see §7) — it no longer just disappears with no record of money owed back.
  - **Refund percentage depends on how far the trip had gotten.** Before the assigned driver has
    acknowledged the booking on their dashboard (`driver_acknowledged_at`) — or for any self-drive
    booking, which has no driver-acknowledgment concept at all — cancelling refunds everything
    paid. Once the driver has acknowledged and committed to the trip, a client cancelling
    themselves only gets half back. Staff can override this when cancelling on a customer's
    behalf by flagging `driver_at_fault` (e.g. the driver went unavailable, or delayed without
    telling anyone) — through no fault of the client's, so it's still a full refund regardless of
    acknowledgment. This flag is staff-only; a client cancelling their own booking has no way to
    know why their driver went quiet, so it's silently ignored if a non-staff request sends it.
    The rule actually used is remembered on the booking (`cancellation_full_refund`) so a
    late-arriving payment tops the refund up by the same rule, not a freshly re-derived one.

## 6. Payments

- **Who gets paid depends on who owns the car.** A fleet partner or driver-partner can set
  **Where You Get Paid** (`payments.PayAccount`: their own Paybill, a bank account through the
  bank's Paybill, a Till, or an M-Pesa number) - from Admin → Where You Get Paid, the driver
  portal, or a platform admin's **Where paid** button on the Fleet Partners / Drivers lists.
  Once set, every *new* booking on their cars is created with `Booking.pays_owner_directly`:
  M-Pesa prompts pay the owner's account straight away (sent with the platform's Daraja keys -
  Rentipay's routing; a Till uses Buy Goods; a plain phone number can't be prompted, so those
  customers pay from the M-Pesa menu), the payment pages show the owner's details, cash is the
  owner's to keep, **no DriverPayout is created**, a refund is the **owner's** to send (marked
  "Owner refunds" in Admin → Refunds; automatic M-Pesa refunds are refused), and a driver-partner
  can confirm a bank transfer into their own account. The flag never flips mid-booking.
- **SilverLake bills those owners its platform fee monthly** (`payments.platform_fees`). On the
  1st, every completed owner-paid trip not yet billed goes on that owner's invoice for last month
  (`SL-FEE-YYYYMM-NNNN`, due in 14 days): the owner's fee % of the fare (FleetPartner
  `platform_fee_percent`, or 15% for a driver-partner - self-drive trips included) plus 100% of
  any protection plan. A trip is never billed twice; one completed late goes on next month's.
  Owners pay from Admin → Platform Fees or Driver portal → Platform Fees with an M-Pesa prompt
  into SilverLake's own account; a platform admin can record a bank payment, remind, cancel, or
  bill a month early. Reminders go 3 days before the due date and every 3 days while unpaid.
  **Overdue owners' cars are hidden from the fleet** until they pay, unless a platform admin ticks
  "Keep cars listed". SilverLake's own cars, owners
  without an account, and older bookings keep paying SilverLake as below.
- **M-Pesa STK Push** (Paybill) is the primary payment rail — a customer gets a prompt
  on their phone and pays directly into the till.
- **Cash and card payments** go through a two-step **declare → confirm** flow, not a single
  self-reported "record payment" click. A driver declares exactly what the client says they're
  paying and by which method - this creates a pending payment with the amount locked in. The
  driver then separately **confirms** once they've actually received it; confirming takes no
  amount at all, since it was already fixed at declaration, so a driver can't quietly confirm
  less than what was agreed. Confirming a **cash** payment also emails every active staff account
  immediately - unlike M-Pesa (a receipt number lands right away) or card, cash leaves no
  independent record anywhere until it's actually collected from the driver, so staff get their
  own heads-up rather than only finding out later while reconciling payouts. Both cash and card
  are flagged for admin verification before they can trigger a real payout — see §7.
- **The client can also self-declare a cash payment**, from the same no-login `/pay/:token` page
  used for M-Pesa, instead of waiting for the driver to type the amount on their behalf. The
  client picks Cash, ticks an explicit acknowledgment ("I confirm I am giving KES X in cash
  directly to my driver, {name}"), and submits - this creates the same pending declare-then-confirm
  Payment a driver-side declaration would, so the driver still has to separately confirm receiving
  it before it counts toward the balance. Only available on bookings with a driver assigned (cash
  has to be handed to someone), and the page shows an "Awaiting Driver Confirmation" state once
  declared so the client can't declare the same payment twice.
- Any staff account (support staff or superadmin) can **remind a driver** about a pending
  (declared but unconfirmed) payment straight from **Admin → Payments** - a "Remind Driver" button
  emails the driver directly, pointing them back to their portal to confirm it. Capped to once an
  hour per payment so the button can't be used to spam a driver, and it's a no-op nudge only -
  it doesn't touch the payment's amount, status, or balance itself.
- Separately, **Admin → Bookings** flags any non-cancelled booking with an outstanding balance and
  a "Remind Driver" button next to it - this covers a booking that's simply underpaid, whether or
  not anything has actually been declared yet (the Payments-page reminder above only works once a
  specific cash/card payment is already sitting pending). Same one-per-hour cooldown, same no-op
  nudge behavior.
- **These reminders now also fire automatically**, so a stuck booking doesn't just sit there until
  a staff member happens to notice it. The same background sweep that expires stale M-Pesa
  payments (see §15) also checks every booking that's past its scheduled end date and still open
  (`needs_attention`) with a driver assigned: whichever of the three reminders above actually
  applies (unconfirmed declared payment, undeposited cash, or a plain outstanding balance) gets
  auto-sent, reusing the exact same emails and one-hour cooldowns the manual buttons use - a
  recent manual reminder isn't immediately duplicated by this, and vice versa. If the same booking
  is *still* unresolved **3+ days** past its scheduled end date, staff get a one-time email and
  admin notification of their own naming exactly what's still outstanding - the automated nudges
  clearly aren't working on their own, so a human needs to step in and chase it directly.
- Every payment path rejects a **zero or negative amount**, and refuses to accept a payment
  against a booking that's already cancelled or completed.
- The M-Pesa callback (Safaricom telling us a payment succeeded) is protected by a private secret
  baked into the callback URL — without it, the request is rejected outright. This closes off a
  theoretical way someone could have faked a "payment successful" notification.
- **Rate limiting** caps how many times the sensitive public endpoints can be hit in a given
  window: login (10/min), registration (5/hour), password reset requests (5/hour), both M-Pesa
  STK push triggers (5/min) — the last one specifically because each request can fire a real
  prompt on a customer's phone, so it's the one most worth capping if a link ever leaked — and
  the no-login payment-dispute link (10/hour).

## 7. Payouts, Refunds & Trust

This is the part of the system most exposed to someone's word being wrong, since a driver
self-reporting a cash payment isn't independently verified the way M-Pesa is.

- **Driver payout math only applies when the driver actually owns the vehicle.** For an
  individual driver-partner's own car (`Vehicle.is_company_owned=False`, no `owner`), SilverLake
  keeps a **15% platform fee** and the driver is owed the remaining **85%**, same as before. For a
  **company-owned vehicle** (`is_company_owned=True`, the default for anything added directly via
  Admin → Fleet) with an employee driver merely assigned to it, there's no payout at all — the
  driver is an operator, not an owner, so the full fare is SilverLake's revenue. Self-drive
  bookings likewise have no driver payout. A vehicle created via the driver-onboarding/vehicle-
  submission approval flow is automatically marked `is_company_owned=False`, since it's the
  driver-partner's own car by definition.
- **Fleet Partners** (Admin → Fleet Partners, SilverLake-superadmin-only — see §2) are registered
  companies with their own fleet, distinct from an individual driver-partner — one partner can own
  many vehicles, possibly driven by different people. Registering one with a `contact_email`
  **automatically creates and invites their first Org Admin account**: the new account gets a
  "set your password" email (the same token-based reset-link mechanism as a regular password
  reset — nothing is ever emailed as plain text) rather than existing SilverLake staff having to
  hand a partner a password directly. If `contact_email` wasn't set at registration, the
  **Invite Admin** button sends it once it's added; a partner's own org-admin can also invite more
  staff into their own organization from Admin → Users → Invite Staff, same secure email flow.
  Every client payment — for SilverLake's own fleet, an individual driver-partner's car, or a
  FleetPartner's own vehicle — goes through **SilverLake's single Paybill**, by design: a
  `FleetPartner` holds no payment details of its own at all (no Paybill/Till/Daraja fields exist
  on the model), since routing money away from SilverLake's own account would make the platform
  fee harder to actually collect, not easier. A FleetPartner-owned
  vehicle's booking creates a real `DriverPayout` — same mechanism as an individual driver-partner,
  just with `organization` set instead of `driver`, and at that partner's own negotiated
  `platform_fee_percent` instead of the fixed 15% individual rate. SilverLake keeps the fee as
  revenue immediately (`platform_fees_earned`/the dashboard's "Platform Fee Earned"); the remainder
  is owed back to the partner and disbursed by staff through the exact same Admin → Payouts
  verify/mark-paid flow as any driver payout.
- **A payout is only created once the booking is fully paid** — not merely deposited — so the
  business never queues a payout for money it hasn't actually collected yet.
- **Cash/card-sourced payouts need explicit sign-off.** If any payment behind a payout was cash
  or card (self-reported, no bank confirming either), that payout is flagged "Needs Verification"
  and can't be marked paid until a superadmin explicitly verifies it. M-Pesa-confirmed payouts
  skip this, since Safaricom's own confirmation already is the verification.
- **Verifying requires a note.** The verify action rejects an empty note - a superadmin has to
  record how it was actually reconciled (e.g. "called customer, confirmed KES 5000 received"),
  so verifying is an attested action with a trail rather than a button clicked on trust.
- **Cash specifically also requires a matching Paybill deposit before its payout can be verified.**
  Collecting cash from a client and depositing that cash into the company's own Paybill (400200, Account No. 01101465587001)
  are two separate real-world events - a driver confirming they received cash doesn't by itself
  mean the company actually has that money. The driver logs the deposit themselves from the
  Driver Portal (amount + M-Pesa reference for the Paybill deposit itself); the deposited amount
  can never be less than what was collected. `verify()` hard-rejects while any cash payment on
  the booking is still missing a matching deposit - not just a UI convention, enforced server-side.
  Card payments skip this (no physical cash involved). Staff can nudge a driver who's sitting on
  undeposited cash with a "Remind Deposit" button on Admin → Payments, same one-hour cooldown as
  the other payment reminders.
- **A customer can dispute a cash payment.** The email notifying them a cash payment was
  recorded includes a no-login "Dispute This Payment" link (same customer_token mechanism as the
  payment page). Filing a dispute flags the payment and - if the payout hasn't been paid out yet -
  forces it back to "Needs Verification" even if a superadmin had already verified it, since a
  dispute arriving afterward means that verification needs to be redone. Only cash payments can
  be disputed right now; M-Pesa is already independently confirmed by its own gateway, and card
  doesn't have an equivalent self-service dispute flow yet.
- **The declare → confirm split (see §6) is itself the main safeguard against a driver
  shortchanging a client.** Because the amount is fixed the moment the client states it - before
  the driver ever touches money - there's no step where a driver could quietly confirm receiving
  less than what was actually collected. This is a process control, not a technical guarantee
  that the driver's declared amount matches the real world; the customer dispute link and the
  superadmin verification note are what catch it if it doesn't.
- **A verified payout can be disbursed automatically via M-Pesa, not just marked paid by hand.**
  "Disburse via M-Pesa" (Admin → Payouts) sends the payout straight to the recipient's M-Pesa
  number via Safaricom's B2C API, staying pending until Safaricom's own result callback confirms
  it actually landed — the same initiate-then-callback shape the customer-facing STK Push already
  uses. Entirely optional and currently dormant in production (needs its own separate Safaricom
  "Go Live" registration, distinct from the customer-facing one) — **Mark Paid** remains the
  default, always-available manual fallback either way, and nothing about the existing
  verify-then-pay flow changed.
- **The Payouts page covers both individual drivers and FleetPartner organizations together**,
  with a Drivers / Fleet Partners filter (list view and CSV export) to isolate one or the other —
  renamed from "Driver Payouts" once fleet partners became a real, growing share of that ledger,
  not just an edge case.
- **Refunds are tracked, and can be disbursed automatically via M-Pesa or by hand.** Cancelling a
  paid booking creates a `Refund` record automatically, showing up on the admin Refunds page as
  "Pending." From there, a superadmin can either send the money back manually and click
  **Mark Issued** (with a reference number), or click **Disburse via M-Pesa** to send it straight
  to the customer's own phone via Safaricom's B2C API — the exact same mechanism and
  initiate-then-callback shape as the driver/FleetPartner payout disbursement above, sharing the
  same result callback (a refund and a payout are both just money leaving SilverLake's Paybill).
  Currently dormant in production pending the same B2C "Go Live" registration payouts need; Mark
  Issued remains the always-available manual fallback either way.
- **Cancelling voids any unpaid payout.** If a booking's driver payout hadn't been disbursed yet
  when the booking got cancelled, that payout is automatically voided — a cancelled trip can't
  still owe a driver their cut. This also covers a payment that was already in flight before the
  cancellation and only confirms afterward (e.g. an M-Pesa prompt sent moments before the
  customer cancelled) — it can never queue a new payout, and instead tops up the refund to match
  what's actually been paid.
- **A payment retry can't quietly become a double payment.** If an M-Pesa prompt is still
  possibly active (sent in the last minute), trying again on the same booking is blocked with a
  clear message instead of firing a second concurrent prompt.
- **Every sensitive admin action is recorded in the Activity Log** — who did it and when. This
  covers payout verify/mark-paid, refund mark-issued, suspend/activate, role changes, editing or
  deleting a booking/vehicle/review, managing a vehicle's gallery, and approving/rejecting a
  driver application or vehicle submission.
- **Deleting a user, driver, or vehicle can't take their financial history with them.** A
  customer's bookings, a driver's payouts, and a vehicle's booking record are all protected —
  trying to delete an account or vehicle that still has any of these on file is blocked with a
  clear message ("suspend the account instead") rather than silently cascading the deletion
  through every payment, payout, and refund tied to it.
- **Django's own built-in admin site is a local-development tool only, not a second production
  admin surface.** It's only reachable when `DEBUG` is on. It used to be reachable in production
  too, and its own bulk actions bypassed two of the safeguards above (cash-payout verification
  and driver-rating recalculation on review approval) — those are fixed regardless, but the real
  admin surface for day-to-day use is always the Vue dashboard described in §10.

## 8. Reviews

Customers can review a completed trip once; staff moderate (approve/reject) before a review is
public. Reviews are tied to both the booking and the driver, and a driver's displayed rating is
recalculated automatically (the average of their approved reviews) every time one is approved,
rejected, or deleted — it doesn't just sit at the default forever.

- **The public reviews page and home page are view-only.** There's no way to submit a review
  from either — the only legitimate way to leave one is reviewing your own completed booking
  (from My Bookings, while logged in). The public API is read-only too, not just the UI.
- **Driver identity is never shown publicly on a review.** The public listing shows the rating,
  comment, and customer name only — not which driver or booking it's about. Staff still see that
  detail on the admin Reviews page, since they need it to moderate accurately.

## 9. Email Notifications & Announcements

Individual state-change notifications ("your booking was confirmed") go out as branded HTML
email via Gmail SMTP — there's no in-app bell/toast for these specifically. The brand icon is
embedded inline (Content-ID, not a remote URL) in every one, so it still renders even when a
client blocks remote images.

- Account activation (customer)
- Booking confirmed (customer)
- **Booking cancelled (customer)** — whether they cancelled it themselves or staff did
- New booking, please review (driver) — sent the moment an online customer books them
- Trip completed / review invite (customer)
- **Refund issued (customer)** — their only signal the money actually went out, beyond checking their own statement
- Cash payment recorded (customer) — an independent check, since they didn't initiate it
- Cash payment recorded (driver) — confirms the amount and that it's queued for admin verification
- **Cash payment recorded (admin, BCC to staff)** — cash leaves no independent trail anywhere until this
- **Cash deposit logged (admin, BCC to staff)** — the driver has now handed that cash to SilverLake's own Paybill, so the payout behind it may be eligible for verification
- **Payout paid (driver)** — their receipt that a payout actually went out
- Driver portal invite (driver)
- Driver suspended, with reason (driver)
- Driver marked themselves away (admin, BCC to staff)
- New driver application submitted (admin)
- **Driver application rejected (applicant)** — approval already emailed the portal invite; rejection previously left the applicant never hearing back at all
- New vehicle submitted by a driver (admin)
- **Vehicle submission approved / rejected (driver)** — previously the driver only found out by checking their own portal
- **Support ticket marked in progress (customer)** — a heads-up that staff have actually started
  looking into it, not just silence until it's fully resolved (see §11)
- Support ticket resolved (customer), with the resolution note

Every email send is wrapped so a failure (bad SMTP config, etc.) never blocks the underlying
action — a booking still confirms even if the confirmation email fails to send.

**Announcements** are a separate, in-app-only mechanism for one-way broadcasts — a superadmin
writes a message and picks exactly one audience (**Staff**, **Drivers**, or **Clients**), from
**Admin → Announcements**. No email is sent; it just shows as a dismissible banner the next time
someone in that audience is in the app (public site header, Driver Portal, or admin dashboard,
matching their role). A user can belong to more than one audience — e.g. a staff member who's
also booked a car sees both "staff" and "clients" announcements. Dismissing one just marks it
read for that user; it doesn't delete or deactivate it for anyone else. Deactivating or deleting
an announcement is superadmin-only — broadcasting to a whole group (or taking one down) is
significant enough that it isn't a day-to-day support-staff action.

Support staff *can* propose an announcement, but only to **Clients**, and it doesn't go out
immediately — it's created **pending**, invisible to anyone, until a superadmin approves or
rejects it from the same page. Approving flips it live exactly like a superadmin-authored one;
rejecting keeps it off (optionally with a short note the submitting staff member can see on their
own submission). Staff only ever see their own proposals in the admin list, not the full
broadcast history.

An announcement can optionally be given a **duration** ("Show For" in the creation form — 1/3/7/14/30
days, or never) which sets `expires_at`; past that time it silently stops being served to its
audience (and can no longer be marked read) without anyone having to remember to deactivate it by
hand. Leaving it on "Never expires" keeps the old always-on behavior.

## 10. The Admin Dashboard

A custom Vue dashboard at `/admin` (not Django's built-in admin) — everything staff need lives
in one consistent UI. Bookings, Users, Fleet, Payments, and Drivers each have a debounced search
box plus a couple of exact-match filter dropdowns, layered on top of org-scoping server-side:

- **In-app notifications** — a bell in the header (polling every 30s for the unread count,
  loading the actual list only when opened) covers driver acknowledgment, new bookings,
  cancellations, cash payments recorded, disputes filed/resolved, drivers marking themselves
  away, and new driver/vehicle submissions — the one notification channel that isn't email (see
  `notifications` app; every event already emailing someone now also creates one of these
  alongside it, plus two - driver acknowledgment and dispute resolution - that previously had
  no notification of any kind). Org-scoped the same way as every other admin resource: an
  org-scoped account only sees its own organization's events; platform-only events (new driver
  applications, vehicle submissions, a driver going away) are invisible to org-scoped staff,
  same as Fleet Partners or the Activity Log. The Driver Portal (§ below) gets its own,
  separately-scoped bell off the same `notifications` app - a driver being booked, one of their
  trips getting cancelled, a payment/cash-deposit reminder aimed at them, their own payout being
  paid, and their submitted vehicle being approved/rejected - never mixed with the admin
  dashboard's feed or another driver's. A payout being paid on a FleetPartner-owned vehicle
  instead notifies that organization's own admin bell, not any driver's - there's no individual
  driver payout recipient in that case (see Booking._has_payout_recipient). A logged-in **customer** gets a third, independently
  scoped bell in the public site's own nav bar - their booking confirmed/cancelled, a cash/card
  payment recorded, their trip completed (review invite), and a refund issued - scoped to their
  own account only, via `/api/notifications/`. Every one of these events is system-generated
  except one: a genuine platform superadmin can send a one-off manual message straight to a
  specific organization's own admin(s) - a "Notify" button on Admin → Fleet Partners opens a
  small compose modal (see `AdminFleetPartnerViewSet.notify`) - platform-superadmin-only, since
  it's a direct line to one specific partner, not something a partner's own org-admin can send
  to themselves or to another organization. Each bell also has its own settings panel (gear icon)
  where a user mutes/unmutes individual event types for their own feed only - a per-user
  preference, never something one org-admin's choice imposes on another admin at the same
  organization.

- **Dashboard** — revenue collected, platform fees earned, payouts owed/paid, bookings by status,
  user/driver counts (including pending applications and drivers currently away), fleet counts,
  pending reviews, and **pending refunds**.
- **Analytics** — a 12-month revenue trend, top vehicles by revenue, and a new-vs-repeat customer
  split, each with a "View as Table" fallback alongside the chart. Beyond the raw totals already on
  the main Dashboard, this is where a superadmin actually looks for a trend rather than a snapshot.
- **CSV export** — Bookings, Payments, and Payouts each have an "Export CSV" button that downloads
  exactly what's currently on screen: it reuses the same query the list view itself uses, so it's
  already org-scoped and respects whatever search/status/date filter is active, for accounting/tax/
  reconciliation work outside the app.
- **Users** — list, edit details, grant/revoke staff & superadmin roles, suspend/activate,
  create accounts directly. A genuine platform superadmin can also **impersonate** a customer or
  driver account directly from here — a driver impersonation session is read-only (can look, can't
  act), useful for reproducing a support issue exactly as that person sees it without being able to
  accidentally change anything on their behalf.
- **Drivers** — manage live drivers plus the driver-application and vehicle-submission review
  queues, all in one page.
- **Bookings** — full oversight, manual status changes, and (superadmin only) editing the
  booking itself — e.g. fixing a booking assigned to the wrong driver. Rows past their scheduled
  end date but still open are highlighted **Needs Attention** (see §5), and a "Trip" column
  shows driver-confirmed start/end timestamps.
- **Fleet** — full vehicle CRUD, toggle availability, assign which driver drives a company-owned
  vehicle (a driver-partner's own submitted car is assigned automatically), manage a vehicle's
  photo gallery beyond its single cover image, and view/log its service history (see §3).
- **Fleet Types** — add/edit/remove the vehicle categories offered across the site (used to be a
  fixed enum in code); a type still in use by a vehicle, submission, or application can't be
  deleted, but can be deactivated to stop offering it going forward without losing history.
- **Fleet Map** — live map of where each vehicle currently is, self-reported by whichever driver
  has an active trip in it via their browser's GPS; vehicles with no recent fix are listed
  separately rather than guessed at.
- **Reviews** — approve/reject, delete.
- **Payouts** — the driver payout ledger; verify and mark paid.
- **Refunds** — the refund ledger; mark issued.
- **Payments** — the raw payment log.
- **Activity Log** — who performed which sensitive action, and when. Org-scoped like every
  other admin resource: an Org Admin/Staff sees only entries whose target resolves to their own
  organization (a booking, payment, payout, or refund tied to one of their own vehicles) - a
  genuine SilverLake staff/superadmin sees everything, including entries with no derivable
  organization at all (driver suspensions, announcements, fleet-type/taxonomy changes, driver
  applications - none of these belong to any one partner's fleet, so they stay platform-only,
  same visibility they always had).
- **Announcements** — superadmins broadcast to staff, drivers, or clients directly; support staff
  can propose a client-facing announcement that stays pending until a superadmin approves or
  rejects it (see §9).
- **Support Tickets** — the admin side of the customer support/dispute system (see §11).
- **Loyalty Tiers** — superadmin-only; add/edit/remove tiers and their completed-trip threshold
  and discount percent (see §12).
- **Blog** — superadmin-only authoring for marketing/SEO content (see §13).

Every page is mobile-responsive: the sidebar collapses to a horizontal scrolling nav, stat grids
drop to a single column, and every table scrolls horizontally instead of breaking the layout.

## 11. Customer Support & Disputes

A logged-in customer can file a support ticket (My Bookings → "Report an Issue," or the account
support page) — category, subject, description, and optional photos, with a booking attached if
it's about a specific trip. Deliberately a single-resolution-note model, not full back-and-forth
threading: staff mark a ticket **In Progress** (emails/notifies the customer that it's being looked
at) then **Resolved** with a required resolution note explaining what was done. A customer can
**reopen** a resolved ticket — this puts it back to Open, but leaves the previous resolution note
in place (only overwritten by the *next* resolution), so a repeatedly-reopened ticket only ever
shows its most recent outcome.

Platform-only (Admin → Support Tickets), not scoped to any one FleetPartner — a general question
with no booking attached has no owning organization to scope it to anyway, and customer support is
a SilverLake-wide function regardless.

## 12. Loyalty Program

A customer's tier — Bronze, Silver, Gold, or Platinum by default, admin-configurable — is based on
their lifetime **completed** trip count (deliberately narrower than the "genuine booking" definition
used for referral credit or the analytics new-vs-repeat split: only a trip that actually finished
counts). Reaching a tier with a nonzero discount percent applies that discount automatically to
every booking from then on, stacking on top of a discount code if one's also used (code first,
loyalty discount computed off the already-discounted total). A customer's own Profile page shows
their current tier, discount, completed-trip count, and how many more trips until the next tier.
Admin → Loyalty Tiers (superadmin-only) is where the tiers themselves — name, trip threshold,
discount percent — are configured.

## 13. Blog

A superadmin-only content channel for marketing/SEO — travel tips, destination guides, fleet or
driver spotlights — separate from Announcements (which are one-way in-app broadcasts, not public
content). Authored with a rich-text editor (bold/italic/headings/lists/links/inline images), the
body sanitized server-side before it's ever stored (strips anything like a stray `<script>` tag or
an `onclick` attribute, not just at render time) since it's rendered directly on the public site. A
post stays invisible on the public `/blog` listing and its own permalink page until explicitly
published; unpublishing takes it back down without deleting it.

## 14. Legal & Compliance

- Public **Terms**, **Privacy**, and **Refund Policy** pages.
- Self-drive bookings require a license and ID/passport on file before the booking is valid.
- Vehicles with lapsed insurance or inspection are hidden automatically (§3).

## 15. What's Tested

907 automated backend tests currently cover booking validation, payment guards, payout timing and
verification, refund creation/voiding (including late payments arriving after cancellation), the
audit log (now covering every sensitive admin action, not just the earliest ones), the
delete-protection rules (including fleet-type deletion blocked while still in use), rate limiting,
the STK-push retry cooldown, session/token revocation on logout and password change, driver
booking notifications/acknowledgment, driver-defaulting, driver-side trip completion, admin driver
assignment, driver rating recalculation, admin booking edits, vehicle gallery management, payment
status polling, self-service profile updates, the public reviews API's read-only/no-driver-details
restrictions, fleet-type CRUD and permission tiers, the Django admin's own bulk-action fixes,
live vehicle-location reporting (only accepted for the assigned driver's own currently-active
trip), the trip start/end lifecycle (including the one case a late payment is allowed to
auto-complete a booking), vehicle service-history logging (driver scoped to their own vehicle;
admin can log for any vehicle), the time-based service-due calculation and its exposure to staff
and the owning driver, profile photo upload/removal (including the file-size limit and that it
appears in the login response), announcement audience targeting/permissions, the staff-propose
/superadmin-approve workflow for client-facing announcements, and announcement expiry (past
expires_at stops it showing or being markable read; no expires_at never expires), the mandatory reconciliation note
on cash/card-payout verification and the customer-facing cash-payment dispute flow (including
that a dispute re-locks an already-verified payout), the driver declare/confirm payment flow for
cash, card, and M-Pesa (including that confirming takes no amount and that a cash confirmation
notifies staff by email), the client's own no-login cash self-declaration (rejected without a
driver assigned, showing up as pending until the driver confirms it), the staff payment-reminder,
booking-balance-reminder, and cash-deposit-reminder actions and their one-per-hour cooldowns, the
cash-to-Paybill deposit logging (amount can't be less than collected, reference format-validated
and normalized to uppercase, one deposit per payment) and its payout-verification gate (cash needs
a matching deposit; card doesn't), that same undeposited-cash gate now also holding back trip
*completion* itself (a fully-paid-in-cash trip stays open - not an error, just deferred, same as
a nonzero balance already defers it - until the driver logs the Paybill deposit, at which point
logging it completes the trip immediately if that was the only thing still holding it back; the
driver's manual Complete Trip button and the admin set-status action both reject outright with a
clear message if attempted while cash is still undeposited), that logging a cash deposit itself
also emails staff and creates an admin notification (mirroring the existing cash-payment-recorded
staff heads-up, since this is the point SilverLake actually has the money, not just the driver's
word), fleet-partner CRUD (superadmin-only, and that an org-admin can never change even their own
platform fee), the
ownership-aware payout split routed to the right recipient (company-owned vehicles create no
payout at all; a driver-partner's own car pays the driver at the fixed 15% rate; a
FleetPartner-owned vehicle pays the *organization*, not the driver operating it, at that
partner's own negotiated rate), the superadmin-only per-partner dashboard breakdown
(bookings/revenue/collected/platform-fee-earned/payout-owed/payout-paid, cancelled bookings
excluded, inactive partners excluded), the full organization-scoping sweep (an Org Admin sees only
their own vehicles/bookings/payments/payouts/refunds/staff, is forced into their own org on
vehicle creation and staff invites, and is rejected from every SilverLake-only resource - Fleet
Partners, fleet-type mutation, driver applications, vehicle submissions, the Activity Log - while
a genuine SilverLake superadmin keeps unrestricted access to everything), the partner-registration
and invite-staff email flows (auto-invite on registration, no-op without a contact email, resend
via Invite Admin), the admin list search/filtering (a shared case-insensitive `search_filter`
helper reused across Bookings, Users, Fleet, Payments, and Drivers, plus each view's own
exact-match filters - status/service type, role, category/availability, method/status - always
layered on top of, never instead of, org-scoping), the org-scoping check on stk-push (the one
payment endpoint that resolves its booking from the request body rather than an org-scoped
queryset, so it needs its own explicit check to stop one organization's staff charging another's
booking), the overpayment guard (a SQLite write-lock, forced via the same technique as the
double-booking fix below, serializes concurrent payment attempts on one booking; the amount still
unresolved in any PENDING payment is reserved against what a new one can ask for, and confirming a
stale declared cash/card payment re-checks the balance as it stands now, not as it stood at
declaration time), the staff email sent the moment a customer disputes a cash payment, every
offline-payment amount being parsed via core.utils.parse_amount (Decimal, never float, so a
value like 2333.10 can't drift through binary floating-point conversion), the stale-M-Pesa
exclusion (a PENDING mpesa payment older than 5 minutes is treated as an abandoned STK push and
stops being reserved against the balance, so a dead one can't permanently block the customer from
paying another way - cash/card stay reserved no matter how old, since a driver can legitimately
take a while to confirm one) and its companion `expire_stale_mpesa_payments` management command
(no Safaricom Transaction Status Query integration exists to actually ask Safaricom, so this
infers abandonment from elapsed time instead - the sweep now also runs automatically every 5
minutes via an in-process background thread started from `PaymentsConfig.ready()`, see
`payments.scheduler`, so the management command is only needed for an immediate one-off run),
the scheduler's own startup guard (never starts during `manage.py test`/`migrate`/`shell`/etc.,
starts exactly once under `runserver`'s real worker rather than twice under the autoreloader,
and starts under a bare production WSGI/ASGI process that never goes through `manage.py` at
all), the automated stuck-booking escalation sweep sharing that same background thread (a
needs_attention booking with a driver assigned gets whichever of the three manual reminders
actually applies auto-sent, respecting the same one-hour cooldown fields the manual buttons use
so the two never double up; a booking with no driver, one that isn't yet overdue, or one that's
fully paid and just needs a trip-lifecycle confirmation is left alone entirely; staff get a
one-time email/notification of their own once a booking is still unresolved 3+ days past its
scheduled end date, and never a second time for the same booking), the driver-acknowledgment
deadline sharing that same background sweep (1 hour for a same-day pickup, 2 hours for anything
booked further ahead, measured from when the booking was placed; staff get a one-time email/
notification the moment it passes with no acknowledgment and the driver hasn't already started
the trip - deliberately immediate, not the payment sweep's 3-day grace period above, since a
customer whose driver goes quiet can't wait days to find out; already-acknowledged, cancelled/
completed, and walk-in bookings are all correctly left alone), that escalation linking straight
to the specific booking, pre-filtered in the admin Bookings list (search param built from the
customer's name), rather than just the unfiltered list - reassigning is a driver dropdown right
there in that same row, no separate edit screen needed, a walk-in booking confirming
immediately with nothing paid and being able to start its trip right away (no deposit gate the
way an online booking has), the per-user notification
mute/preferences system shared across all three bells (muting an
event hides it from that one user's own feed, unread count, and mark-all-read immediately, but
never from another user who'd otherwise see the exact same underlying notification - e.g. two
admins in the same organization - since it's checked at read time, not baked into the
notification itself at creation; unmuting restores it; muting an already-muted event or an
invalid event is handled cleanly), the cancellation refund-percentage rule (full
refund before the driver has acknowledged the trip, or for any self-drive booking; half refund
once the driver has acknowledged and a client cancels themselves; full refund again if staff flag
driver_at_fault; a late-arriving payment tops the refund up by the same rule the cancellation
itself used, not a freshly re-derived one; the driver_at_fault flag is silently ignored from a
non-staff request, whether via the general cancel endpoint or the admin set-status endpoint), the
in-app notification org-scoping (a platform account sees every notification, including
platform-only ones; an org-scoped account only sees its own organization's, and can't mark
another org's notification read; unread-count and mark-all-read are per-user, not global), the
Activity Log's own org-scoping (an org-admin sees only entries whose target resolves to their
own organization - e.g. reassigning a booking's driver logs the organization derived from
`booking.vehicle.owner` - and never a platform-only entry like a driver suspension or an
announcement; a genuine SilverLake staff/superadmin still sees every entry regardless of
organization) and
one integration test per event confirming it actually fires (driver acknowledgment, new booking
- both online and driver-onsite -, cancellation, a confirmed cash payment - but not a confirmed
card payment -, a filed dispute, and the new resolve-dispute action, which also requires a note
the same way payout verification does, deliberately leaves the payout's own verification state
untouched, and logs to the Activity Log), the driver portal's own notification scoping (a driver
only ever sees their own notifications, never another driver's or the admin dashboard's, and
each of the 6 driver-facing events - being booked, a cancelled trip, payment/cash-deposit
reminders, a payout paid, a vehicle submission approved/rejected - actually fires one), the same
scoping guarantee for a customer's own feed (never another customer's, never staff's or a
driver's) across its 5 events (booking confirmed, cancelled, a payment recorded for either cash
or card, a trip completed, a refund issued), the manual per-organization notify action (reaches
only that organization's own admin, requires a message, logs to the Activity Log, and is rejected
for anyone who isn't a genuine platform superadmin - including that same organization's own
admin), and (using real threads
against a live test transaction, not a
single-connection simulation) that two concurrent booking requests for the same vehicle can't
both succeed.

Everything shipped since 2026-07-05 has its own equivalent coverage: vehicle condition report
creation from both the driver and admin entry points; the full admin analytics endpoints (revenue
trend, top vehicles, new-vs-repeat split); Sentry-adjacent health-check reporting; the support
ticket lifecycle (creation, category/booking-ownership validation, in-progress/resolved
transitions and their customer notifications, reopening without losing the prior resolution
note, permission tiers); loyalty tier derivation (trip-count thresholds, discount stacking with a
discount code, the boundary cases at each tier); the CSV export endpoints (org-scoping and active
filters carried through to the export, malformed date-range rejection); the M-Pesa B2C
disbursement flow for both driver/FleetPartner payouts and customer refunds (credential-gating
with a friendly not-configured message, phone normalization, every guard mark_paid/mark_issued/
verify already enforce, the shared result-callback correctly routing to whichever of the two it
belongs to, success/failure/security paths, permission tiers); the Payouts recipient filter; 2FA
(the full enable → password-gated login → emailed code → verify loop, expiry, the 5-attempt
lockout, code reuse rejection, staff-only gating); and Kenyan phone-number format validation at
every collection point (registration, profile edit, driver applications, admin-created
drivers/customers/fleet partners, walk-in and government-contract bookings). Run the whole suite
with:
```
python manage.py test
```

## 16. What's Still Open Before Launch

**The app is already live** — EC2 (`13.127.111.71`), fronted by nginx + Let's Encrypt TLS, on both
`silverlakecarentals.com` and the original `13-127-111-71.sslip.io` address, with GitHub Actions
building to ECR and deploying on every push to `main`. `ALLOWED_HOSTS`/`CORS_ALLOWED_ORIGINS`/
`FRONTEND_URL` all point at the real domains, not `localhost`. File storage is real MySQL (RDS) +
S3, not local disk. None of that is still open — what's left is genuinely narrower:

- **Real M-Pesa production credentials** — still pointed at Safaricom's sandbox. This is the one
  hard blocker to taking real customer payments: needs the business's own Paybill and a Daraja
  "Go Live" application.
- **`www.silverlakecarentals.com` isn't pointed at the server yet** — still resolves to the
  registrar's default parking page; the apex domain (no `www`) already works correctly. A DNS fix
  on the registrar's side, not a code or server issue.
- **M-Pesa B2C automated payouts and refund disbursement are both built but dormant** (see §7) —
  needs its own separate Safaricom "Go Live" application (distinct from the customer-facing STK
  Push one). Manual Mark Paid / Mark Issued both work today regardless.
- **Sentry error tracking is built but not active in production** — no `SENTRY_DSN` set yet, so a
  production bug is currently only discovered if a user reports it.
- **No dependency-vulnerability scanning until 2026-07-21** — now fixed: `pip-audit`/`npm audit`
  run in CI on every push, plus a Dependabot config for scheduled update PRs.
- **No Content-Security-Policy header** — stored user content (blog posts) is sanitized
  server-side, but there's no CSP as a second XSS defense layer.
- **File uploads are validated by extension and size only**, not actual file content/magic bytes.
- **No documented backup/disaster-recovery plan** for the production RDS instance.
- **Single EC2 instance** — no redundancy or failover.
- **Multi-tenancy is built for the core admin surface, not exhaustively everywhere.** An Org
  Admin/Org Staff account (see §2) is correctly scoped for fleet, bookings, payments, payouts,
  refunds, reviews, drivers, their own staff, and the Activity Log (an org's own actions only,
  inferred per entry from whatever got logged - see §10/§15; a handful of action types have no
  derivable owning organization at all - driver suspensions, announcements, fleet-type/taxonomy
  changes, driver applications - and stay SilverLake-only, the same visibility they always had).
  Not scoped: the public-facing site (deliberately — customers browse one shared fleet across
  every organization; see §3). Reviews scope via a booking's vehicle, so older free-form
  testimonials with no booking attached never show up in an org's own queue.
- **A `FleetPartner`'s own Paybill/Daraja credentials are captured but deliberately unused** —
  confirmed with the user (2026-07-10) that this stays this way: every client payment routes
  through SilverLake's single Paybill regardless of vehicle ownership, precisely so the platform
  fee is never at risk of not being collected. Don't build per-partner STK-push routing unless the
  user explicitly asks for it again - it was proposed, then deliberately reversed.

See `PAYMENT_SECURITY.md` for a deeper dive specifically on the payment-trust fixes, and the
separate business-model document for the revenue/growth reasoning behind the driver-partner
marketplace.
