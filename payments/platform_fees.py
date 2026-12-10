"""SilverLake's monthly platform-fee invoices to car owners who are paid directly.

A booking with Booking.pays_owner_directly sends all its money to the car's owner (see
payments.pay_accounts), so SilverLake bills its cut back afterwards - the Rentipay model:
- Fee per completed trip: the owner's fee % of the fare (trip total minus protection plan) -
  FleetPartner.platform_fee_percent, or Booking.PLATFORM_FEE_PERCENT for a driver-partner - plus
  100% of any protection plan, which has always been platform-only revenue.
- On the 1st of each month every completed owner-paid trip not yet billed (ended up to the end of
  last month) goes on that owner's invoice for last month - so a trip completed late lands on the
  next month's invoice, never missed and never billed twice (PlatformFeeLine is OneToOne on it).
- Owners pay by M-Pesa prompt into SilverLake's own account (mpesa.active_config, no owner
  destination); a platform admin can record a bank payment by hand.
- Reminders before and after the due date; overdue and unpaid, the owner's cars drop out of
  fleet.models.visible_vehicles until it's paid (or a platform admin ticks keep_listed).
"""
import logging
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from bookings.models import Booking, BookingStatus

from . import mpesa
from .models import (
    PLATFORM_FEE_PAYMENT_TERMS_DAYS,
    PaymentStatus,
    PlatformFeeInvoice,
    PlatformFeeLine,
    PlatformFeePayment,
)
from .pay_accounts import owner_of

logger = logging.getLogger(__name__)

# How often an unpaid owner is reminded, and how soon before the due date the first one goes.
REMINDER_COOLDOWN = timedelta(days=3)
REMIND_BEFORE_DUE = timedelta(days=3)
MAX_PROMPT_AMOUNT = Decimal('250000')


class FeeError(Exception):
    """A business-rule failure with a message safe to show the person who caused it."""


def previous_month(today=None):
    """(first day, last day) of the month before `today`."""
    today = today or timezone.localdate()
    last = today.replace(day=1) - timedelta(days=1)
    return last.replace(day=1), last


def fee_for_booking(booking):
    """{'fare', 'fee_percent', 'fee_amount', 'protection_plan_amount', 'amount'} for one trip."""
    if booking.vehicle.owner_id:
        percent = booking.vehicle.owner.platform_fee_percent
    else:
        percent = Booking.PLATFORM_FEE_PERCENT
    protection = booking.protection_plan_amount or Decimal('0')
    fare = booking.total_amount - protection
    fee = (fare * percent / Decimal('100')).quantize(Decimal('0.01'))
    return {
        'fare': fare, 'fee_percent': percent, 'fee_amount': fee,
        'protection_plan_amount': protection, 'amount': fee + protection,
    }


def billable_bookings(period_end):
    """Completed owner-paid trips that ended on or before period_end and haven't been billed."""
    return (
        Booking.objects.filter(
            pays_owner_directly=True, status=BookingStatus.COMPLETED, end_date__lte=period_end,
            platform_fee_line__isnull=True,
        )
        .select_related('vehicle__owner', 'vehicle__driver')
        .order_by('end_date', 'pk')
    )


def generate_invoices(period_start=None, today=None):
    """Bills last month (or the month starting period_start). Idempotent per owner and month: an
    owner who already has an invoice for that month is skipped - their newer trips go on next
    month's. Returns the invoices created."""
    if period_start is None:
        period_start, period_end = previous_month(today)
    else:
        period_end = (period_start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)

    by_owner = defaultdict(list)
    for booking in billable_bookings(period_end):
        kind, owner = owner_of(booking.vehicle)
        if owner is not None:
            by_owner[(kind, owner.pk)].append((owner, booking))

    issued_on = today or timezone.localdate()
    created = []
    for (kind, _), items in by_owner.items():
        owner = items[0][0]
        if PlatformFeeInvoice.objects.filter(**{kind: owner, 'period': period_start}).exists():
            continue
        fees = [(booking, fee_for_booking(booking)) for _, booking in items]
        total = sum((fee['amount'] for _, fee in fees), Decimal('0'))
        if total <= 0:
            continue
        with transaction.atomic():
            invoice = PlatformFeeInvoice.objects.create(
                **{kind: owner}, period=period_start, amount=total,
                due_date=issued_on + timedelta(days=PLATFORM_FEE_PAYMENT_TERMS_DAYS),
            )
            PlatformFeeLine.objects.bulk_create([
                PlatformFeeLine(invoice=invoice, booking=booking, **fee) for booking, fee in fees
            ])
        created.append(invoice)
        _tell_owner(invoice, reminder=False)
    return created


def run_monthly_billing(today=None):
    """The scheduler's hook: bills last month on the 1st of each month (safe to call every tick -
    generate_invoices skips owners already billed)."""
    today = today or timezone.localdate()
    if today.day != 1:
        return []
    return generate_invoices(today=today)


def owner_contact(invoice):
    """(email, portal path) for the owner of an invoice."""
    if invoice.organization_id:
        return invoice.organization.contact_email, '/admin/platform-fees'
    return invoice.driver.email, '/driver/platform-fees'


def _tell_owner(invoice, reminder):
    """Email + in-app notification. Never raises - a broken email server mustn't stop billing."""
    from core.email_utils import send_branded_email
    from notifications.models import NotificationEvent
    from notifications.services import notify

    email, path = owner_contact(invoice)
    month = f'{invoice.period:%B %Y}'
    balance = f'KES {invoice.balance_due:,.0f}'
    overdue = invoice.status == 'overdue'
    if reminder:
        message = (f'Platform fee {invoice.number} for {month} is overdue: {balance}' if overdue
                   else f'Reminder: platform fee {invoice.number} for {month} ({balance}) is due {invoice.due_date:%d %b}')
    else:
        message = f'Your SilverLake platform fee for {month}: {balance}, due {invoice.due_date:%d %b}'
    try:
        notify(
            NotificationEvent.PLATFORM_FEE_DUE, message,
            organization=invoice.organization if invoice.organization_id else None,
            driver=invoice.driver if invoice.driver_id else None, link_path=path,
        )
    except Exception:
        logger.exception('Could not notify owner about fee invoice %s', invoice.pk)
    if not email:
        return
    try:
        send_branded_email(
            subject=message,
            template_name='emails/platform_fee_invoice.html',
            context={
                'invoice': invoice, 'lines': invoice.lines.select_related('booking__vehicle'),
                'month': month, 'balance': balance, 'reminder': reminder, 'overdue': overdue,
                'portal_url': f"{settings.FRONTEND_URL.rstrip('/')}{path}",
            },
            recipient_list=[email],
        )
    except Exception:
        logger.exception('Could not email fee invoice %s', invoice.pk)


def remind_unpaid(now=None):
    """Scheduler sweep: reminds owners whose invoice is due within REMIND_BEFORE_DUE or overdue,
    at most once per REMINDER_COOLDOWN."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    sent = 0
    for invoice in PlatformFeeInvoice.objects.filter(is_cancelled=False, due_date__lte=today + REMIND_BEFORE_DUE):
        if invoice.balance_due <= 0:
            continue
        if invoice.last_reminded_at and now - invoice.last_reminded_at < REMINDER_COOLDOWN:
            continue
        _tell_owner(invoice, reminder=True)
        invoice.last_reminded_at = now
        invoice.save(update_fields=['last_reminded_at'])
        sent += 1
    return sent


def overdue_owner_ids(today=None):
    """({FleetPartner ids}, {Driver ids}) with an overdue, unpaid fee invoice that isn't marked
    keep_listed - their cars are hidden from the fleet (see fleet.models.visible_vehicles)."""
    today = today or timezone.localdate()
    orgs, drivers = set(), set()
    for invoice in PlatformFeeInvoice.objects.filter(is_cancelled=False, keep_listed=False, due_date__lt=today):
        if invoice.balance_due > 0:
            (orgs if invoice.organization_id else drivers).add(invoice.organization_id or invoice.driver_id)
    return orgs, drivers


def prompt_payment(invoice, phone_number, amount=None):
    """M-Pesa prompt to the owner's phone for (part of) the invoice, paid into SilverLake's own
    account. Returns the PlatformFeePayment."""
    from .invoices import normalize_phone

    if invoice.is_cancelled:
        raise FeeError('This invoice was cancelled.')
    balance = invoice.balance_due
    if balance <= 0:
        raise FeeError('This invoice is already paid. Thank you!')
    if not mpesa.prompts_configured():
        from .pay_accounts import manual_instructions, platform_destination

        raise FeeError(f"M-Pesa prompts aren't available yet. {manual_instructions(platform_destination())} "
                       f'Use reference {invoice.number}.')
    try:
        phone = normalize_phone(phone_number)
    except Exception as exc:
        raise FeeError(str(exc)) from exc
    amount = balance if amount in (None, '') else Decimal(str(amount))
    amount = amount.quantize(Decimal('1'))
    if amount < 1 or amount > min(balance, MAX_PROMPT_AMOUNT):
        raise FeeError(f'Enter an amount between KES 1 and KES {min(balance, MAX_PROMPT_AMOUNT):,.0f}.')
    if invoice.payments.filter(status=PaymentStatus.PENDING, method='mpesa',
                               created_at__gte=timezone.now() - timedelta(seconds=60)).exists():
        raise FeeError('A payment prompt was just sent. Complete it, or wait a minute and try again.')
    payment = PlatformFeePayment.objects.create(invoice=invoice, method='mpesa', amount=amount, phone_number=phone)
    try:
        result = mpesa.initiate_stk_push(phone, amount, invoice.number, f'Fee {invoice.number[-4:]}')
    except Exception as exc:
        payment.status = PaymentStatus.FAILED
        payment.save(update_fields=['status'])
        logger.exception('Fee invoice STK push failed for %s', invoice.pk)
        raise FeeError('Could not reach M-Pesa right now. Please try again shortly.') from exc
    payment.mpesa_checkout_request_id = result.get('CheckoutRequestID', '')
    payment.save(update_fields=['mpesa_checkout_request_id'])
    return payment


def record_manual_payment(invoice, amount, reference, user):
    if invoice.is_cancelled:
        raise FeeError('This invoice was cancelled.')
    amount = Decimal(str(amount)).quantize(Decimal('0.01'))
    if amount <= 0:
        raise FeeError('Amount must be greater than zero.')
    return PlatformFeePayment.objects.create(
        invoice=invoice, method='manual', amount=amount, status=PaymentStatus.SUCCESSFUL,
        note=(reference or '')[:200], recorded_by=user,
    )


def apply_callback(checkout_request_id, result_code, receipt=''):
    """Called from the shared STK callback when the CheckoutRequestID isn't a booking payment.
    Returns True if it belonged to a fee invoice."""
    payment = PlatformFeePayment.objects.filter(mpesa_checkout_request_id=checkout_request_id).first()
    if payment is None or not checkout_request_id:
        return False
    if result_code == 0:
        payment.status = PaymentStatus.SUCCESSFUL
        payment.mpesa_receipt_number = receipt or ''
    else:
        payment.status = PaymentStatus.FAILED
    payment.save(update_fields=['status', 'mpesa_receipt_number'])
    return True



def resolve_pending_fee_payment(payment):
    """Same as services.resolve_pending_mpesa_payment, for an owner's fee prompt: asks Safaricom
    once the callback is late, gives up after STK_GIVE_UP_AFTER. Never raises."""
    from .services import STK_GIVE_UP_AFTER

    if payment.status != PaymentStatus.PENDING or payment.method != 'mpesa':
        return payment.status
    outcome = 'pending'
    if payment.mpesa_checkout_request_id:
        try:
            outcome = mpesa.query_stk_status(payment.mpesa_checkout_request_id)
        except mpesa.StkQueryError as exc:
            logger.warning('STK status check failed for fee payment %s: %s', payment.pk, exc)
    if outcome == 'pending':
        if timezone.now() - payment.created_at <= STK_GIVE_UP_AFTER:
            return payment.status
        outcome = 'failed'
    # Only if still pending - if the callback got there first, its answer stands.
    PlatformFeePayment.objects.filter(pk=payment.pk, status=PaymentStatus.PENDING).update(
        status=PaymentStatus.SUCCESSFUL if outcome == 'paid' else PaymentStatus.FAILED,
    )
    payment.refresh_from_db()
    return payment.status


def check_pending_fee_payments():
    """Scheduler sweep: fee prompts pending longer than STK_QUERY_AFTER are checked with Safaricom."""
    from .services import STK_QUERY_AFTER

    if not mpesa.prompts_configured():
        return
    cutoff = timezone.now() - STK_QUERY_AFTER
    for payment in PlatformFeePayment.objects.filter(status=PaymentStatus.PENDING, method='mpesa', created_at__lt=cutoff):
        resolve_pending_fee_payment(payment)


def check_fee_payment_while_polling(payment):
    """The owner's page polls the payment's status - ask Safaricom when the callback is late, at
    most once per STK_POLL_CHECK_EVERY (the same rule as booking payments)."""
    from django.core.cache import cache

    from .services import STK_POLL_CHECK_EVERY

    if payment.status != PaymentStatus.PENDING or payment.method != 'mpesa':
        return
    if timezone.now() - payment.created_at < STK_POLL_CHECK_EVERY or not mpesa.prompts_configured():
        return
    if cache.add(f'fee-poll-check:{payment.pk}', 1, int(STK_POLL_CHECK_EVERY.total_seconds())):
        resolve_pending_fee_payment(payment)
