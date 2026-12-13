import logging
import re
from datetime import timedelta
from decimal import Decimal

from decouple import UndefinedValueError
from django.db import OperationalError, transaction
from django.db.models import Sum
from django.utils import timezone

from bookings.models import Booking, BookingStatus, booking_reference

from . import mpesa
from .models import CashDeposit, DriverPayout, Payment, PaymentMethod, PaymentStatus, RefundStatus

logger = logging.getLogger(__name__)

# Shown to the caller when the SQLite write-lock forced below (see _lock_booking) can't be
# acquired before the database's own timeout - a concurrent request is mid-transaction against
# the same booking right now, so this one should just be retried rather than failing outright.
CONCURRENT_UPDATE_MESSAGE = 'This booking is being updated by another request right now. Please try again.'

# A real STK Push either resolves - via Safaricom's callback - within seconds of the customer
# approving or dismissing the prompt on their phone, or never resolves at all because they let it
# time out. There's no in-between, so a payment still PENDING this long after being created is
# practically certain to have been abandoned, not genuinely still in flight - this project has no
# Safaricom Initiator credentials for the Transaction Status Query API that would let us ask
# instead of inferring it from elapsed time. Used to stop excluding a dead STK push from
# _pending_payments_total, so it can't permanently block the customer from paying the same
# balance another way; payments.management.commands.expire_stale_mpesa_payments uses the same
# threshold to actually mark these FAILED rather than leaving them stuck PENDING forever.
STALE_MPESA_PENDING_THRESHOLD = timedelta(minutes=5)


# A prompt's callback normally lands within seconds. If it hasn't after STK_QUERY_AFTER, ask
# Safaricom directly (mpesa.query_stk_status) instead of assuming it failed - a customer who paid
# while the callback was lost (server restarting, network blip) must still show as paid. Only
# after STK_GIVE_UP_AFTER with no outcome is it marked failed. The same timings as Rentipay.
STK_QUERY_AFTER = timedelta(minutes=2)
STK_GIVE_UP_AFTER = timedelta(hours=24)
# How often one payment may be re-checked while a page is polling its status.
STK_POLL_CHECK_EVERY = timedelta(seconds=15)


def resolve_pending_mpesa_payment(payment):
    """Asks Safaricom about one PENDING M-Pesa payment and applies the answer: paid (and the
    booking confirmed if that covers the deposit), failed, or left pending. Never raises - a
    Safaricom outage just means asking again later. Returns the payment's status."""
    if payment.status != PaymentStatus.PENDING or payment.method != PaymentMethod.MPESA:
        return payment.status
    outcome = 'pending'
    if payment.mpesa_checkout_request_id:
        try:
            outcome = mpesa.query_stk_status(payment.mpesa_checkout_request_id)
        except mpesa.StkQueryError as exc:
            logger.warning('STK status check failed for payment %s: %s', payment.pk, exc)
    if outcome == 'pending':
        if timezone.now() - payment.created_at <= STK_GIVE_UP_AFTER:
            return payment.status
        outcome = 'failed'
    with transaction.atomic():
        fresh = Payment.objects.select_for_update().get(pk=payment.pk)
        if fresh.status != PaymentStatus.PENDING:
            payment.refresh_from_db()
            return payment.status  # the callback got there first
        fresh.status = PaymentStatus.SUCCESSFUL if outcome == 'paid' else PaymentStatus.FAILED
        fresh.save(update_fields=['status'])
    if outcome == 'paid':
        fresh.booking.confirm_if_deposit_met()
    payment.refresh_from_db()
    return payment.status


def check_while_polling(payment):
    """Called by the payment-status endpoints a page polls: once a prompt has waited
    STK_POLL_CHECK_EVERY without a callback, ask Safaricom - at most once per that interval per
    payment - so the customer sees "paid" in seconds even if the callback was lost."""
    from django.core.cache import cache

    if payment.status != PaymentStatus.PENDING or payment.method != PaymentMethod.MPESA:
        return
    if timezone.now() - payment.created_at < STK_POLL_CHECK_EVERY or not mpesa.prompts_configured():
        return
    if not cache.add(f'stk-poll-check:{payment.pk}', 1, int(STK_POLL_CHECK_EVERY.total_seconds())):
        return
    resolve_pending_mpesa_payment(payment)


def expire_stale_mpesa_payments():
    """Resolves PENDING M-Pesa prompts whose callback never came. With Daraja configured, each one
    pending longer than STK_QUERY_AFTER is checked with Safaricom (resolve_pending_mpesa_payment);
    without it there's no way to ask, so - as before - anything pending longer than
    STALE_MPESA_PENDING_THRESHOLD is marked FAILED (a late callback still marks it paid). Shared by
    the expire_stale_mpesa_payments management command and payments.scheduler's background sweep.
    Returns how many were marked failed."""
    now = timezone.now()
    pending = Payment.objects.filter(method=PaymentMethod.MPESA, status=PaymentStatus.PENDING)
    if not mpesa.prompts_configured():
        return pending.filter(created_at__lt=now - STALE_MPESA_PENDING_THRESHOLD).update(status=PaymentStatus.FAILED)
    failed = 0
    for payment in pending.filter(created_at__lt=now - STK_QUERY_AFTER).select_related('booking'):
        if resolve_pending_mpesa_payment(payment) == PaymentStatus.FAILED:
            failed += 1
    return failed


# Mirrors payments.views.REMINDER_COOLDOWN - kept as its own constant rather than imported from
# there, since payments.views already imports from this module and importing back would be
# circular. Long enough that an automated nudge isn't spam, short enough a driver who genuinely
# forgot can be re-poked the same day - same reasoning as the manual Remind buttons, since this
# reuses their exact cooldown fields.
AUTO_REMINDER_COOLDOWN = timedelta(hours=1)

# How many days past a booking's scheduled end date (see Booking.needs_attention) an unresolved
# payment/deposit issue is allowed to sit before staff get pulled in directly - long enough that
# the automated driver nudges above have had a real chance to work, short enough that a booking
# genuinely isn't just quietly forgotten about for a week.
ESCALATE_AFTER = timedelta(days=3)

# How long a driver has, after confirming they've collected cash, before the first automatic
# deposit reminder fires - long enough to actually reach an M-Pesa agent, short enough that
# collected cash doesn't just sit with the driver for days unprompted. Unlike ESCALATE_AFTER
# above, this isn't tied to the booking's end date at all (see remind_undeposited_cash) - cash
# should be deposited promptly regardless of how much of the rental period is left.
CASH_DEPOSIT_REMINDER_GRACE_PERIOD = timedelta(hours=2)

# How long a declared bank transfer sits unconfirmed before the first automatic staff reminder
# fires - longer than cash's grace period, since resolving this means staff checking a bank
# statement (plausibly only reviewed once or twice a day), not a driver who can act on a nudge
# within minutes. Like CASH_DEPOSIT_REMINDER_GRACE_PERIOD, not tied to the booking's end date at
# all (see remind_pending_bank_transfers) - the money either landed or it didn't, regardless of
# how much of the rental period is left.
BANK_TRANSFER_REMINDER_GRACE_PERIOD = timedelta(hours=4)

# How long a DriverPayout can sit unpaid before staff get an automated nudge - deliberately far
# longer than every grace period above. Unlike a bank transfer or a refund, which are urgent the
# moment they're seen, a payout is routinely settled every few days/weeks as a matter of course
# (see remind_aging_unpaid_payouts) - this must never fire on a payout that just hasn't reached
# its normal payment run yet, only one that's genuinely been forgotten.
PAYOUT_REMINDER_GRACE_PERIOD = timedelta(days=7)
# Distinct from AUTO_REMINDER_COOLDOWN (1 hour) - re-paging staff about the same unpaid payout
# every hour would be pure noise at this timescale; every few days keeps it visible without
# becoming background noise.
PAYOUT_REMINDER_COOLDOWN = timedelta(days=3)


def escalate_stuck_bookings():
    """The automated counterpart to the manual Remind Driver/Remind Deposit/Remind Balance
    buttons (see payments.views.PaymentViewSet.remind/.remind_deposit,
    core.views.AdminBookingViewSet.remind_balance) - rather than relying on staff to notice a
    booking has gone quiet and click one of those, this runs on every scheduler tick (see
    payments.scheduler) and does it for them automatically once a booking is needs_attention
    (past its scheduled end date, still open - see Booking.needs_attention, which this mirrors
    exactly). Reuses the exact same reminder functions and cooldown fields the manual buttons
    use, so a recent manual reminder isn't immediately duplicated by this, and vice versa.
    (Undeposited cash is the one exception - see remind_undeposited_cash, which owns nudging the
    driver about that regardless of end_date; this function only still checks for it to decide
    whether to escalate to staff below.)

    If a booking is still unresolved ESCALATE_AFTER days past its scheduled end date, staff get a
    one-time email/notification of their own (see Booking.payment_escalated_at, which guards
    against repeating this every scheduler tick thereafter) - the automated driver nudges clearly
    aren't resolving it on their own, so a human needs to step in and chase it directly. Scoped to
    bookings with a driver assigned, same as every reminder action this reuses - a self-drive
    booking has no driver to nudge in the first place."""
    from bookings.emails import send_booking_balance_reminder_email, send_payment_escalation_staff_notification_email
    from notifications.models import NotificationEvent
    from notifications.services import notify

    from .emails import send_payment_reminder_email

    now = timezone.now()
    today = timezone.localdate()

    stuck_bookings = Booking.objects.filter(
        status__in=[BookingStatus.CONFIRMED, BookingStatus.ONGOING],
        end_date__lt=today,
        driver__isnull=False,
    ).select_related('driver', 'vehicle')

    for booking in stuck_bookings:
        reasons = []

        pending_payment = booking.payments.filter(status=PaymentStatus.PENDING).exclude(
            method=PaymentMethod.MPESA, created_at__lt=now - STALE_MPESA_PENDING_THRESHOLD,
        ).first()
        if pending_payment:
            reasons.append('A declared payment is still unconfirmed by the driver.')
            if not pending_payment.last_reminded_at or now - pending_payment.last_reminded_at >= AUTO_REMINDER_COOLDOWN:
                pending_payment.last_reminded_at = now
                pending_payment.save(update_fields=['last_reminded_at'])
                send_payment_reminder_email(pending_payment)
                notify(
                    NotificationEvent.PAYMENT_REMINDER,
                    f'Please confirm the {pending_payment.get_method_display()} payment you declared',
                    driver=pending_payment.recorded_by_driver, link_path='/driver',
                )

        # Reminding the driver is remind_undeposited_cash's job now (runs independently of
        # end_date, so it starts nudging well before a booking is even overdue) - this only
        # still needs to know *whether* cash is undeposited, to fold it into staff escalation
        # below once the booking itself is stuck.
        if not booking.pays_owner_directly and booking.payments.filter(
            method=PaymentMethod.CASH, status=PaymentStatus.SUCCESSFUL, cash_deposit__isnull=True,
        ).exists():
            reasons.append('Cash was collected but has not been deposited into the Paybill.')

        if booking.balance_due > 0:
            reasons.append(f'KES {booking.balance_due:,.2f} is still owed on this booking.')
            if not booking.last_balance_reminder_at or now - booking.last_balance_reminder_at >= AUTO_REMINDER_COOLDOWN:
                booking.last_balance_reminder_at = now
                booking.save(update_fields=['last_balance_reminder_at'])
                send_booking_balance_reminder_email(booking)

        if reasons and not booking.payment_escalated_at and today - booking.end_date >= ESCALATE_AFTER:
            send_payment_escalation_staff_notification_email(booking, reasons)
            booking.payment_escalated_at = now
            booking.save(update_fields=['payment_escalated_at'])
            notify(
                NotificationEvent.PAYMENT_ESCALATED,
                f'Booking {booking.reference} has an unresolved payment issue {ESCALATE_AFTER.days}+ days after its scheduled return',
                organization=booking.vehicle.owner, link_path='/admin/bookings',
            )


def remind_undeposited_cash():
    """Nudges a driver about cash they've confirmed collecting but not yet deposited into the
    Paybill - runs on every scheduler tick (see payments.scheduler), independent of whether the
    booking's trip has ended yet. escalate_stuck_bookings only starts caring about a booking once
    it's past its scheduled end date, which left a real gap: a driver could sit on cash collected
    on day one of a five-day rental with zero automated nudge until day five. This is the earlier,
    driver-facing half of that same concern - it runs for every undeposited cash payment, not
    just ones already overdue, and is the sole sender of this reminder (escalate_stuck_bookings
    still checks whether cash is undeposited, but only to decide whether to escalate to staff).

    Waits CASH_DEPOSIT_REMINDER_GRACE_PERIOD after the payment was confirmed before the first
    reminder, so a driver isn't nagged the instant they record it - they need real time to reach
    an agent. Re-reminds on AUTO_REMINDER_COOLDOWN thereafter, the same cooldown field/rate the
    manual Remind Deposit button and escalate_stuck_bookings both already use, so none of these
    ever duplicate each other within the same window."""
    from notifications.models import NotificationEvent
    from notifications.services import notify

    from .emails import send_cash_deposit_reminder_email

    now = timezone.now()
    cutoff = now - CASH_DEPOSIT_REMINDER_GRACE_PERIOD

    undeposited = Payment.objects.filter(
        method=PaymentMethod.CASH, status=PaymentStatus.SUCCESSFUL,
        cash_deposit__isnull=True, created_at__lt=cutoff,
        booking__pays_owner_directly=False,  # an owner's own cash is never deposited with SilverLake
    ).select_related('recorded_by_driver')

    for payment in undeposited:
        if payment.last_reminded_at and now - payment.last_reminded_at < AUTO_REMINDER_COOLDOWN:
            continue
        payment.last_reminded_at = now
        payment.save(update_fields=['last_reminded_at'])
        send_cash_deposit_reminder_email(payment)
        notify(
            NotificationEvent.CASH_DEPOSIT_REMINDER, 'Please redeposit the cash you collected into the Paybill',
            driver=payment.recorded_by_driver, link_path='/driver',
        )


def remind_pending_bank_transfers():
    """Nudges staff about a declared bank transfer that's still unconfirmed - runs on every
    scheduler tick (see payments.scheduler), independent of the booking's own end date. The gap
    this closes: cash gets an automatic driver nudge (see remind_undeposited_cash) and M-Pesa
    either resolves via callback within seconds or auto-expires (see
    expire_stale_mpesa_payments) - a bank transfer had neither. Nobody but staff, checking their
    own bank statement, can ever resolve it, and previously nothing prompted them to until
    escalate_stuck_bookings kicked in days after the booking's scheduled end date, by which point
    it may have sat unconfirmed for a very long time regardless of how soon the customer actually
    paid.

    Waits BANK_TRANSFER_REMINDER_GRACE_PERIOD before the first reminder, so staff aren't paged
    the instant a customer declares one - they need real time to actually check the statement.
    Re-reminds on AUTO_REMINDER_COOLDOWN thereafter, the same cooldown field/rate every other
    automated reminder here uses, so this never duplicates a manual nudge (or vice versa)."""
    from notifications.models import NotificationEvent
    from notifications.services import notify

    from .emails import send_bank_transfer_reminder_staff_notification_email

    now = timezone.now()
    cutoff = now - BANK_TRANSFER_REMINDER_GRACE_PERIOD

    pending = Payment.objects.filter(
        method=PaymentMethod.BANK_TRANSFER, status=PaymentStatus.PENDING, created_at__lt=cutoff,
    ).select_related('booking__vehicle__owner')

    for payment in pending:
        if payment.last_reminded_at and now - payment.last_reminded_at < AUTO_REMINDER_COOLDOWN:
            continue
        payment.last_reminded_at = now
        payment.save(update_fields=['last_reminded_at'])
        send_bank_transfer_reminder_staff_notification_email(payment)
        notify(
            NotificationEvent.BANK_TRANSFER_UNCONFIRMED,
            f'Bank transfer for booking {booking_reference(payment.booking_id)} still needs confirming',
            organization=payment.booking.vehicle.owner, link_path='/admin/payments',
        )


def remind_aging_unpaid_payouts():
    """Nudges staff about a DriverPayout that's sat unpaid - or, if it still needs verification,
    unverified - for PAYOUT_REMINDER_GRACE_PERIOD. Runs on every scheduler tick (see
    payments.scheduler). The gap this closes: once a with-driver booking completes,
    Booking._ensure_driver_payout creates the DriverPayout row, but nothing after that ever
    prompts staff to actually verify or pay it - the only signal was the Admin Payouts page, for
    whoever happened to check it. Money owed to a driver-partner or FleetPartner sitting
    unpaid indefinitely is a real relationship/churn risk, the same shape as an unconfirmed bank
    transfer or an unpaid refund, just on a slower clock (see PAYOUT_REMINDER_GRACE_PERIOD for
    why the grace period/cooldown here are so much longer than every other reminder in this
    file).

    A voided payout (the booking behind it was cancelled - see DriverPayout.is_voided) is
    correctly excluded: there's nothing left to pay."""
    from notifications.models import NotificationEvent
    from notifications.services import notify

    from .emails import send_payout_aging_staff_notification_email

    now = timezone.now()
    cutoff = now - PAYOUT_REMINDER_GRACE_PERIOD

    aging = DriverPayout.objects.filter(
        is_paid=False, is_voided=False, created_at__lt=cutoff,
    ).select_related('driver', 'organization', 'booking__vehicle__owner')

    for payout in aging:
        if payout.aging_reminder_sent_at and now - payout.aging_reminder_sent_at < PAYOUT_REMINDER_COOLDOWN:
            continue
        payout.aging_reminder_sent_at = now
        payout.save(update_fields=['aging_reminder_sent_at'])
        send_payout_aging_staff_notification_email(payout)
        recipient_name = payout.driver.full_name if payout.driver_id else payout.organization.name
        notify(
            NotificationEvent.PAYOUT_AGING,
            f'Payout of KES {payout.amount:,.2f} to {recipient_name} still unpaid',
            organization=payout.booking.vehicle.owner, link_path='/admin/payouts',
        )


def _lock_booking(booking):
    """Forces a real write against the booking row as the first statement in the caller's
    transaction - select_for_update() would be the standard way to serialize concurrent requests
    against the same booking, but it's a documented no-op on SQLite (this project's current
    database; see BookingViewSet.create for the same technique used against double-booking a
    vehicle). SQLite acquires a database-level write lock on the first write in a transaction, so
    a second concurrent request touching a payment for this same booking has to wait for this one
    to commit or roll back before its own balance check can even run - without this, two payments
    that each individually fit the remaining balance at the moment they're created could both
    still go on to succeed, together overpaying the booking."""
    Booking.objects.filter(pk=booking.pk).update(updated_at=timezone.now())


def _pending_payments_total(booking, exclude_pk=None):
    """Sum of this booking's still-unresolved payments - money that might land at any moment but
    hasn't yet (Booking.amount_paid only counts SUCCESSFUL ones), so it has to be reserved
    against the remaining balance too. Otherwise a driver-declared cash payment sitting PENDING
    alongside a customer's own M-Pesa attempt could each pass a plain balance_due check
    individually, then both later succeed and overpay the booking.

    A stale PENDING M-Pesa payment (see STALE_MPESA_PENDING_THRESHOLD) is excluded rather than
    reserved - cash/card payments are deliberately left reserved no matter how old (a driver can
    legitimately take a while to confirm one; see PaymentViewSet.remind), but a dead STK push
    would otherwise reserve its amount forever, since nothing ever marks it FAILED on its own."""
    queryset = booking.payments.filter(status=PaymentStatus.PENDING).exclude(
        method=PaymentMethod.MPESA, created_at__lt=timezone.now() - STALE_MPESA_PENDING_THRESHOLD,
    )
    if exclude_pk:
        queryset = queryset.exclude(pk=exclude_pk)
    return queryset.aggregate(total=Sum('amount'))['total'] or Decimal('0')


# Real M-Pesa transaction codes are always exactly 10 characters, start with a letter, and
# contain only uppercase letters/digits after that (e.g. QGH7XXXXXX) - this doesn't confirm the
# code actually exists or matches the deposited amount (that needs Safaricom's Transaction
# Status Query API, which needs Initiator credentials this project doesn't have yet), but it
# does reject obviously-fake input like "asdf" or "12345" before it gets treated as a real
# reference a superadmin might later try to look up.
MPESA_REFERENCE_PATTERN = re.compile(r'^[A-Z][A-Z0-9]{9}$')


class PaymentValidationError(Exception):
    """Raised for a request that fails a business rule (wrong amount, gateway error, etc.) -
    callers turn this into a 400/502 response with the given message."""


# Bookings in these statuses are done - cancelled has nothing left to pay, completed should
# already be settled - so no new payment should ever be recorded against either.
_CLOSED_BOOKING_STATUSES = {BookingStatus.CANCELLED, BookingStatus.COMPLETED}

# How long a just-sent STK push is considered "still might complete" before we'll let the same
# booking try again - short enough that a genuinely abandoned prompt isn't stuck forever, long
# enough to stop a customer firing a second concurrent prompt (and risking paying twice) just
# because our own poll gave up waiting before Safaricom's callback arrived.
STK_PUSH_RETRY_COOLDOWN = timedelta(seconds=60)


def initiate_stk_push_payment(booking, phone_number, amount, invoice=None):
    """Shared by the logged-in customer payment flow, the no-login token payment page and
    invoices (payments.invoices) - validates the amount against the booking, creates the Payment
    row, and kicks off the STK Push prompt. Raises PaymentValidationError on any failure; the
    Payment row it already created is marked FAILED before re-raising so it isn't left stuck as
    PENDING."""
    from .pay_accounts import booking_destination

    if booking.status in _CLOSED_BOOKING_STATUSES:
        raise PaymentValidationError(f'This booking is already {booking.get_status_display().lower()}.')
    if amount <= 0:
        raise PaymentValidationError('Amount must be greater than zero.')
    destination = booking_destination(booking)
    if not destination.can_prompt:
        raise PaymentValidationError(
            f'{destination.owner_name or "This car owner"} is paid to an M-Pesa number, which can\'t receive '
            f'a payment prompt. On M-Pesa, choose Send Money to {destination.phone_number}.'
        )
    # A corporate account is billed by invoice and can settle it in parts - the upfront-deposit
    # rule is for ordinary bookings only (see Booking.bills_via_invoice).
    if not booking.bills_via_invoice and not booking.is_deposit_paid and amount < booking.deposit_amount:
        raise PaymentValidationError(f'First payment must be at least the deposit of {booking.deposit_amount}.')

    try:
        with transaction.atomic():
            _lock_booking(booking)

            available = booking.balance_due - _pending_payments_total(booking)
            if amount > available:
                raise PaymentValidationError(f'Amount exceeds the outstanding balance of {available}.')

            recent_pending = booking.payments.filter(
                method=PaymentMethod.MPESA, status=PaymentStatus.PENDING,
                created_at__gte=timezone.now() - STK_PUSH_RETRY_COOLDOWN,
            ).exists()
            if recent_pending:
                raise PaymentValidationError(
                    'A payment request was already sent to your phone in the last minute. Please '
                    'complete it, or wait a moment before trying again.'
                )

            payment = Payment.objects.create(
                booking=booking, method=PaymentMethod.MPESA, amount=amount, phone_number=phone_number,
                invoice=invoice,
            )
    except OperationalError:
        raise PaymentValidationError(CONCURRENT_UPDATE_MESSAGE)

    try:
        result = mpesa.initiate_stk_push(
            phone_number=phone_number,
            amount=amount,
            account_reference=booking.reference,
            transaction_desc=f'Booking {booking.pk}',
            destination=destination if destination.to_owner else None,
        )
    except Exception as exc:
        payment.status = PaymentStatus.FAILED
        payment.save(update_fields=['status'])
        # Never surface the raw upstream error (e.g. a requests.HTTPError whose message
        # includes Safaricom's own API URL) to the customer - log it for us, show them
        # something they can actually act on.
        logger.exception('M-Pesa STK push failed for booking %s', booking.pk)
        manual = f'Paybill {destination.paybill_number}' if destination.paybill_number else f'Till {destination.till_number}'
        if destination.account_number:
            manual += f' (Account No. {destination.account_number})'
        raise PaymentValidationError(
            f'Could not reach M-Pesa right now. Please try again shortly, or pay directly via {manual}.'
        ) from exc

    payment.mpesa_checkout_request_id = result.get('CheckoutRequestID', '')
    payment.save(update_fields=['mpesa_checkout_request_id'])
    return payment, result


def redeem_referral_credit(booking, user):
    """Applies as many of the customer's own oldest whole referral credits as fit within the
    booking's remaining balance - the admin-configurable amount (accounts.models.
    ReferralSettings) can change over time, so credits on the same account aren't necessarily
    all the same size (see accounts.services.get_redeemable_amount). Immediately SUCCESSFUL,
    unlike M-Pesa/offline payments - there's no external gateway or driver confirmation
    involved, the amount either fits or it doesn't. Recorded as a normal Payment (method=CREDIT)
    so it flows through the exact same amount_paid/balance_due/driver-payout math as any other
    method - Booking.driver_payout_amount is based on total_amount regardless of how the customer
    paid, so this discount comes out of SilverLake's own margin, not the driver's cut. Never
    splits a single credit across two bookings."""
    from accounts.services import consume_referral_credit, get_available_credit_balance, get_redeemable_amount

    if booking.user_id != user.id:
        raise PaymentValidationError("This isn't your booking.")
    if booking.status in _CLOSED_BOOKING_STATUSES:
        raise PaymentValidationError(f'This booking is already {booking.get_status_display().lower()}.')

    try:
        with transaction.atomic():
            _lock_booking(booking)

            available_balance = booking.balance_due - _pending_payments_total(booking)
            amount = get_redeemable_amount(user, available_balance)

            if amount <= 0:
                available_credit = get_available_credit_balance(user)
                if available_credit <= 0:
                    raise PaymentValidationError("You don't have any referral credit available.")
                raise PaymentValidationError(
                    f"Your available credit doesn't fit within the KES {available_balance:,.0f} left to pay "
                    "on this booking."
                )

            payment = Payment.objects.create(
                booking=booking, method=PaymentMethod.CREDIT, amount=amount, status=PaymentStatus.SUCCESSFUL,
            )
            consume_referral_credit(user, amount, booking)
    except OperationalError:
        raise PaymentValidationError(CONCURRENT_UPDATE_MESSAGE)

    booking.confirm_if_deposit_met()
    return payment


# Cash, card, and bank transfer all go through the same declare-then-confirm flow, since none
# of them has a live gateway confirming them the way M-Pesa's STK Push callback does - mpesa
# payments never use these, they go through initiate_stk_push_payment instead. Unlike cash/card,
# a bank transfer is never driver-mediated (see declare_offline_payment/confirm_offline_payment
# below for how `driver` being None is handled for it).
OFFLINE_PAYMENT_METHODS = {PaymentMethod.CASH, PaymentMethod.CARD, PaymentMethod.BANK_TRANSFER}


def declare_offline_payment(booking, method, amount, driver, note=''):
    """Records exactly how much someone says is being paid right now and by which offline method
    (cash, card, or bank transfer). Created as PENDING, not SUCCESSFUL - there's no gateway to
    confirm a cash handoff, an in-person card tap, or a bank transfer against, so the amount only
    becomes real once someone separately confirms it was actually received (see
    confirm_offline_payment). The amount is locked at declaration time and never re-entered at
    confirmation, so confirming can't quietly settle for less than what was agreed.

    For cash/card, `driver` is the driver physically present with the client - the single entry
    point whether it's the driver themselves (see bookings.views.DriverDeclarePaymentView) or the
    client self-declaring via the no-login customer_token page (see
    payments.views.token_declare_cash_payment), both passing the booking's own driver in so
    Driver.cash_payments_enabled only has to be enforced here once. For bank transfer, `driver` is
    just whatever's on the booking (often None, since a self-drive booking has no driver at all)
    - a bank transfer goes straight to SilverLake's own account, no driver involved in the
    transaction itself (see payments.views.token_declare_bank_transfer_payment)."""
    if method not in OFFLINE_PAYMENT_METHODS:
        raise PaymentValidationError('Only cash, card, or bank transfer payments are declared this way - use the M-Pesa flow instead.')
    if booking.status in _CLOSED_BOOKING_STATUSES:
        raise PaymentValidationError(f'This booking is already {booking.get_status_display().lower()}.')
    if amount <= 0:
        raise PaymentValidationError('Amount must be greater than zero.')
    if method == PaymentMethod.CASH and driver is not None and not driver.cash_payments_enabled:
        raise PaymentValidationError('Cash payments are disabled for this driver - use M-Pesa instead.')

    try:
        with transaction.atomic():
            _lock_booking(booking)

            available = booking.balance_due - _pending_payments_total(booking)
            if amount > available:
                raise PaymentValidationError(f'Amount exceeds the outstanding balance of {available}.')

            return Payment.objects.create(
                booking=booking, method=method, amount=amount,
                status=PaymentStatus.PENDING, recorded_by_driver=driver, note=note,
            )
    except OperationalError:
        raise PaymentValidationError(CONCURRENT_UPDATE_MESSAGE)


def confirm_offline_payment(payment):
    """Confirming a previously-declared cash/card/bank-transfer payment (see
    declare_offline_payment) was actually received - takes no amount, since it was already
    locked in when declared. For cash/card this is the driver, who physically received it (see
    bookings.views.DriverConfirmPaymentView); for bank transfer it's staff, checking the money
    actually landed in SilverLake's own account (see core.views payments confirm-bank-transfer
    action) - there's no driver in that transaction at all to confirm it instead. The customer is
    emailed immediately as an independent check, since they didn't initiate this confirmation
    themselves; the driver also gets one of their own, if there is one (send_offline_payment_
    driver_confirmation_email no-ops when recorded_by_driver is None). Cash specifically also
    notifies staff/superadmins directly - unlike M-Pesa, card, or bank transfer (which all leave
    their own external record: a receipt number, a card statement, a bank statement reference),
    cash has no record anywhere else until someone at SilverLake actually collects it from the
    driver, so staff need their own heads-up to keep track of it rather than finding out only
    when reconciling payouts later."""
    if payment.method not in OFFLINE_PAYMENT_METHODS:
        raise PaymentValidationError('Only cash, card, or bank transfer payments are confirmed this way.')

    try:
        with transaction.atomic():
            _lock_booking(payment.booking)
            payment.refresh_from_db()

            if payment.status != PaymentStatus.PENDING:
                raise PaymentValidationError('This payment has already been confirmed, or is no longer pending.')

            # Re-check against the balance as it stands right now, not as it stood when this was
            # declared - something else (the customer's own M-Pesa payment, say) may have
            # covered it in the meantime, and confirming this on top would overpay the booking.
            booking = Booking.objects.get(pk=payment.booking_id)
            if payment.amount > booking.balance_due:
                raise PaymentValidationError(
                    f'Confirming this would overpay the booking (only KES {booking.balance_due} is still due) - '
                    'check whether the customer already paid another way before confirming.'
                )

            payment.status = PaymentStatus.SUCCESSFUL
            payment.save(update_fields=['status'])
    except OperationalError:
        raise PaymentValidationError(CONCURRENT_UPDATE_MESSAGE)

    booking.confirm_if_deposit_met()

    from .emails import (
        send_cash_payment_staff_notification_email,
        send_offline_payment_driver_confirmation_email,
        send_offline_payment_recorded_email,
    )

    send_offline_payment_recorded_email(payment)
    send_offline_payment_driver_confirmation_email(payment)

    from notifications.models import NotificationEvent
    from notifications.services import notify

    notify(
        NotificationEvent.PAYMENT_RECORDED,
        f'{payment.get_method_display()} payment of KES {payment.amount:,.2f} recorded on booking {booking.reference}',
        user=booking.user, link_path='/account/bookings',
    )

    if payment.method == PaymentMethod.CASH:
        send_cash_payment_staff_notification_email(payment)

        notify(
            NotificationEvent.CASH_PAYMENT_RECORDED,
            f'KES {payment.amount:,.2f} cash recorded for booking {booking.reference}',
            organization=booking.vehicle.owner, link_path='/admin/payments',
        )

    return payment


def log_cash_deposit(payment, amount, mpesa_reference, driver):
    """A driver logging that they've deposited cash they collected (see
    confirm_offline_payment) into the company Paybill - the second half of the cash-payment
    trust chain (see CashDeposit). The deposited amount can never be less than what was
    collected: this is a hard rejection, not a warning, since it's the one automatic check
    standing between a driver quietly keeping part of the cash and their payout still going
    through. A superadmin still has to cross-check mpesa_reference against the real Paybill
    statement by hand (see AdminDriverPayoutViewSet.verify) - this doesn't replace that, it just
    makes shortchanging impossible to do silently."""
    if payment.method != PaymentMethod.CASH:
        raise PaymentValidationError('Only cash payments need a deposit logged.')
    if payment.booking.pays_owner_directly:
        raise PaymentValidationError("This booking pays the car's owner directly - the cash is theirs to keep.")
    if payment.status != PaymentStatus.SUCCESSFUL:
        raise PaymentValidationError('Only a confirmed cash payment can have a deposit logged against it.')
    if hasattr(payment, 'cash_deposit'):
        raise PaymentValidationError('A deposit has already been logged for this payment.')

    mpesa_reference = mpesa_reference.strip().upper()
    if not mpesa_reference:
        raise PaymentValidationError('The M-Pesa reference for the Paybill deposit is required.')
    if not MPESA_REFERENCE_PATTERN.match(mpesa_reference):
        raise PaymentValidationError(
            f'"{mpesa_reference}" doesn\'t look like a real M-Pesa reference (should be 10 characters, '
            'starting with a letter, e.g. QGH7XXXXXX). Check the deposit confirmation SMS and try again.'
        )
    if amount < payment.amount:
        raise PaymentValidationError(
            f'Deposited amount (KES {amount}) is less than the cash collected (KES {payment.amount}). '
            'The full amount collected must be deposited.'
        )

    cash_deposit = CashDeposit.objects.create(
        payment=payment, amount=amount, mpesa_reference=mpesa_reference, logged_by=driver,
    )

    from .emails import send_cash_deposit_staff_notification_email

    send_cash_deposit_staff_notification_email(cash_deposit)

    from notifications.models import NotificationEvent
    from notifications.services import notify

    notify(
        NotificationEvent.CASH_DEPOSIT_LOGGED,
        f'KES {amount:,.2f} cash deposit logged for booking {booking_reference(payment.booking_id)}',
        organization=payment.booking.vehicle.owner, link_path='/admin/payouts',
    )

    return cash_deposit


# A driver's/organization's phone number is entered once, at signup/setup time, by an admin -
# unlike a customer's own STK Push number (typed fresh at checkout), it could have been stored in
# any of the shapes Kenyan phone numbers commonly get written in (07..., +254..., 254...).
_MPESA_PHONE_PATTERN = re.compile(r'^254[17]\d{8}$')


def _normalize_mpesa_phone(raw):
    digits = re.sub(r'\D', '', raw or '')
    if digits.startswith('0') and len(digits) == 10:
        digits = '254' + digits[1:]
    elif len(digits) == 9 and digits[0] in '17':
        digits = '254' + digits
    return digits


def initiate_payout_disbursement(payout):
    """Sends a driver's/FleetPartner's verified payout straight to their M-Pesa number via
    Safaricom's B2C API (see payments.mpesa.initiate_b2c_payment), instead of a staff member
    wiring it by hand and clicking Mark Paid. Leaves the payout unpaid (is_paid stays False)
    until Safaricom's own result callback confirms it actually landed (see
    payments.views.mpesa_b2c_result) - the same initiate-then-callback shape
    initiate_stk_push_payment already uses for customer payments. Reuses the exact same guard
    checks AdminDriverPayoutViewSet.mark_paid/verify already enforce for the manual path, so B2C
    can't be used to route around them."""
    if payout.is_paid:
        raise PaymentValidationError('This payout has already been paid.')
    if payout.is_voided:
        raise PaymentValidationError('This payout was voided because the booking was cancelled.')
    if payout.needs_verification and not payout.is_verified:
        raise PaymentValidationError('This payout must be verified before it can be disbursed.')

    if payout.driver_id:
        raw_phone, recipient_label = payout.driver.phone_number, 'driver'
    else:
        raw_phone, recipient_label = payout.organization.payout_phone_number, 'partner organization'
    phone = _normalize_mpesa_phone(raw_phone)
    if not _MPESA_PHONE_PATTERN.match(phone):
        raise PaymentValidationError(
            f'This {recipient_label} has no valid M-Pesa number on file to disburse this payout to.'
        )

    try:
        result = mpesa.initiate_b2c_payment(
            phone_number=phone, amount=payout.amount,
            remarks=f'SilverLake payout for booking {booking_reference(payout.booking_id)}',
            occasion=f'Payout {payout.id}',
        )
    except UndefinedValueError as exc:
        raise PaymentValidationError(
            'M-Pesa B2C payouts are not configured yet - use Mark Paid to pay this out manually instead.'
        ) from exc
    except Exception as exc:
        logger.exception('M-Pesa B2C disbursement failed for payout %s', payout.pk)
        raise PaymentValidationError(
            'Could not reach M-Pesa right now. Please try again shortly, or use Mark Paid to pay this out manually.'
        ) from exc

    payout.b2c_conversation_id = result.get('ConversationID', '')
    payout.b2c_failed_at = None
    payout.save(update_fields=['b2c_conversation_id', 'b2c_failed_at'])
    return payout


def initiate_refund_disbursement(refund):
    """Sends a cancelled booking's refund straight to the customer's own M-Pesa number via
    Safaricom's B2C API - the same mechanism and shape as initiate_payout_disbursement (credential
    gating, phone validation, initiate-then-callback via payments.views.mpesa_b2c_result). Leaves
    the refund Pending until the callback confirms it landed; Mark Issued remains the always-
    available manual fallback either way."""
    if refund.status == RefundStatus.ISSUED:
        raise PaymentValidationError('This refund has already been issued.')
    if refund.booking.pays_owner_directly:
        # The money went straight to the car's owner, so it's theirs to give back - SilverLake
        # never held it. Staff mark it issued once the owner confirms they've refunded.
        raise PaymentValidationError(
            "This booking was paid straight to the car's owner, so the owner sends this refund. "
            'Mark it issued once they confirm.'
        )

    phone = _normalize_mpesa_phone(refund.booking.customer_phone)
    if not _MPESA_PHONE_PATTERN.match(phone):
        raise PaymentValidationError(
            'This customer has no valid M-Pesa number on file to disburse this refund to.'
        )

    try:
        result = mpesa.initiate_b2c_payment(
            phone_number=phone, amount=refund.amount,
            remarks=f'SilverLake refund for booking {booking_reference(refund.booking_id)}',
            occasion=f'Refund {refund.id}',
        )
    except UndefinedValueError as exc:
        raise PaymentValidationError(
            'M-Pesa B2C payouts are not configured yet - use Mark Issued to send this refund manually instead.'
        ) from exc
    except Exception as exc:
        logger.exception('M-Pesa B2C disbursement failed for refund %s', refund.pk)
        raise PaymentValidationError(
            'Could not reach M-Pesa right now. Please try again shortly, or use Mark Issued to send this refund manually.'
        ) from exc

    refund.b2c_conversation_id = result.get('ConversationID', '')
    refund.b2c_failed_at = None
    refund.save(update_fields=['b2c_conversation_id', 'b2c_failed_at'])
    return refund
