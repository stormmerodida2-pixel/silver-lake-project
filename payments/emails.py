from decouple import config
from django.conf import settings
from django.contrib.auth import get_user_model

from core.email_utils import send_branded_email

from .models import PaymentMethod

User = get_user_model()


def send_offline_payment_recorded_email(payment):
    """Sent the moment a cash, card, or bank transfer payment is confirmed - the customer didn't
    initiate this confirmation themselves, so this is their one independent check: if they never
    actually paid (or a different amount), this email is what tips them off to dispute it. Only
    cash gets a dispute link right now (see payments.views.token_dispute_payment) - card and bank
    transfer don't have an equivalent self-service flow yet. Swallowed silently on failure so a
    misconfigured SMTP server never blocks the payment from being confirmed."""
    booking = payment.booking
    if not booking.customer_email:
        return
    method_label = payment.get_method_display()
    context = {
        'first_name': booking.customer_name.split()[0],
        'amount': f'{payment.amount:,.2f}',
        'method_label': method_label,
        # Blank, not a "your driver" fallback, when there's genuinely no driver involved (a bank
        # transfer goes straight to SilverLake's own account) - the template only renders the
        # "reported by X" clause at all when this is truthy.
        'driver_name': payment.recorded_by_driver.full_name if payment.recorded_by_driver else '',
        'booking_id': booking.pk,
        'balance_due': f'{booking.balance_due:,.2f}',
    }
    if payment.method == PaymentMethod.CASH:
        frontend_url = config('FRONTEND_URL', default='http://localhost:5173')
        context['dispute_url'] = f'{frontend_url}/dispute-payment/{booking.customer_token}/{payment.pk}'
    try:
        send_branded_email(
            subject=f'{method_label} payment recorded on your SilverLake booking {booking.reference}',
            template_name='emails/offline_payment_recorded.html',
            context=context,
            recipient_list=[booking.customer_email],
        )
    except Exception:
        pass


def send_cash_payment_staff_notification_email(payment):
    """Notifies every active staff account the moment a driver confirms a cash payment. Unlike
    M-Pesa (a receipt number lands immediately) or card, cash leaves no independent record
    anywhere until someone at SilverLake actually collects it from the driver - staff need their
    own heads-up to keep track of it, not just find out later while reconciling payouts. Cash
    only: M-Pesa and card already leave their own trail via a gateway."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    booking = payment.booking
    send_branded_email(
        subject=f'Cash payment recorded — SilverLake booking {booking.reference}',
        template_name='emails/cash_payment_staff_notification.html',
        context={
            'amount': f'{payment.amount:,.2f}',
            'customer_name': booking.customer_name,
            'driver_name': payment.recorded_by_driver.full_name if payment.recorded_by_driver else 'Unknown driver',
            'booking_id': booking.pk,
            'balance_due': f'{booking.balance_due:,.2f}',
            'payments_url': f'{settings.FRONTEND_URL}/admin/payments',
        },
        # Real staff addresses go in bcc so they don't see each other's emails; the To:
        # header just needs a placeholder so the message isn't sent with an empty To.
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_bank_transfer_reminder_staff_notification_email(payment):
    """Notifies every active staff account that a declared bank transfer has sat unconfirmed for
    a while - unlike cash (an automatic driver nudge, then staff escalation if that doesn't work)
    or M-Pesa (resolves itself via callback within seconds, or auto-expires), a bank transfer has
    no driver to nudge and no gateway callback - only staff, checking their own bank statement,
    can ever resolve it. Without this, an unconfirmed bank transfer had no automated follow-up at
    all until Booking.needs_attention kicked in days after the trip's own end date, by which point
    the money may have been sitting unconfirmed for a very long time. Includes the reference the
    customer gave, since that (plus the amount) is what staff actually need to find it on the
    real statement."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    booking = payment.booking
    send_branded_email(
        subject=f'Bank transfer awaiting confirmation — SilverLake booking {booking.reference}',
        template_name='emails/bank_transfer_reminder_staff_notification.html',
        context={
            'amount': f'{payment.amount:,.2f}',
            'reference': payment.note or 'Not provided',
            'customer_name': booking.customer_name,
            'booking_id': booking.pk,
            'balance_due': f'{booking.balance_due:,.2f}',
            'payments_url': f'{settings.FRONTEND_URL}/admin/payments',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_cash_deposit_staff_notification_email(cash_deposit):
    """Notifies every active staff account the moment a driver logs a Paybill deposit for cash
    they collected - the second half of the cash-payment trust chain (see CashDeposit). Unlike
    confirming the cash payment itself (which staff already hear about via
    send_cash_payment_staff_notification_email), this is the point SilverLake actually has the
    money, and the payout behind it may now be eligible for verification - worth its own
    heads-up rather than staff only noticing while checking the Payouts page."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    payment = cash_deposit.payment
    booking = payment.booking
    send_branded_email(
        subject=f'Cash deposit logged — SilverLake booking {booking.reference}',
        template_name='emails/cash_deposit_staff_notification.html',
        context={
            'amount': f'{cash_deposit.amount:,.2f}',
            'mpesa_reference': cash_deposit.mpesa_reference,
            'customer_name': booking.customer_name,
            'driver_name': cash_deposit.logged_by.full_name if cash_deposit.logged_by else 'Unknown driver',
            'booking_id': booking.pk,
            'payouts_url': f'{settings.FRONTEND_URL}/admin/payouts',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_payment_disputed_staff_notification_email(payment):
    """Notifies every active staff account the moment a customer disputes a self-reported cash
    payment (see payments.views.token_dispute_payment) - the one independent check on a driver's
    own word, and possibly the only signal staff get that a payout which may already be verified
    (or even paid out) needs to be revisited. Email is this app's only notification channel, so
    without this a dispute could otherwise sit unnoticed until someone happens to browse the
    Payments list."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    booking = payment.booking
    send_branded_email(
        subject=f'Payment disputed — SilverLake booking {booking.reference}',
        template_name='emails/payment_disputed_staff_notification.html',
        context={
            'amount': f'{payment.amount:,.2f}',
            'customer_name': booking.customer_name,
            'driver_name': payment.recorded_by_driver.full_name if payment.recorded_by_driver else 'Unknown driver',
            'booking_id': booking.pk,
            'dispute_note': payment.dispute_note,
            'payments_url': f'{settings.FRONTEND_URL}/admin/payments',
        },
        # Real staff addresses go in bcc so they don't see each other's emails; the To: header
        # just needs a placeholder so the message isn't sent with an empty To.
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def _company_paybill():
    """SilverLake's own Paybill and account, as set in Admin > M-Pesa (Daraja)."""
    from .mpesa import payment_destination

    return payment_destination()


def send_cash_deposit_reminder_email(payment):
    """Sent when staff nudge a driver who's confirmed collecting cash but hasn't yet redeposited
    it into the company Paybill (see payments.services.log_cash_deposit /
    PaymentViewSet.remind_deposit). Swallowed silently on failure so a misconfigured SMTP server
    never blocks the reminder from being recorded as sent."""
    driver = payment.recorded_by_driver
    booking = payment.booking
    if not driver or not driver.email:
        return
    try:
        send_branded_email(
            subject=f'Reminder: deposit cash to Paybill — SilverLake booking {booking.reference}',
            template_name='emails/cash_deposit_reminder.html',
            context={
                'first_name': driver.full_name.split()[0],
                'amount': f'{payment.amount:,.2f}',
                'customer_name': booking.customer_name,
                'booking_id': booking.pk,
                'driver_portal_url': f'{settings.FRONTEND_URL}/driver',
                'paybill_number': _company_paybill()[0],
                'paybill_account': _company_paybill()[1],
            },
            recipient_list=[driver.email],
        )
    except Exception:
        pass


def send_refund_issued_email(refund):
    """Sent when an admin marks a refund as issued - previously the customer's only signal
    that money actually came back was checking their own M-Pesa/bank statement and guessing.
    Swallowed silently on failure so a misconfigured SMTP server never blocks the refund from
    being marked issued."""
    booking = refund.booking
    if not booking.customer_email:
        return
    try:
        send_branded_email(
            subject=f'Your refund has been issued — SilverLake booking {booking.reference}',
            template_name='emails/refund_issued.html',
            context={
                'first_name': booking.customer_name.split()[0],
                'amount': f'{refund.amount:,.2f}',
                'booking_id': booking.pk,
                'reference': refund.reference,
            },
            recipient_list=[booking.customer_email],
        )
    except Exception:
        pass


def send_refund_owed_staff_notification_email(refund):
    """Notifies every active staff account the moment a Refund record is first created - a
    cancellation, or a late payment/date change that leaves a customer owed money (see
    Booking.mark_cancelled, ._reconcile_refund_after_late_payment, .change_dates). Refunds are
    manual by design (no automated M-Pesa refund API wired up - see Refund's own docstring), so
    without this, nothing told staff a refund was even owed in the first place; the Admin Refunds
    page only helps whoever happens to think to check it. This is the one payment-adjacent staff
    alert here that fires immediately rather than after a grace period (unlike
    send_bank_transfer_reminder_staff_notification_email) - unlike an unconfirmed bank transfer,
    which is genuinely fine to sit for a few hours while staff check a statement, a customer being
    owed money is worth flagging right away."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    booking = refund.booking
    send_branded_email(
        subject=f'Refund owed — SilverLake booking {booking.reference}',
        template_name='emails/refund_owed_staff_notification.html',
        context={
            'amount': f'{refund.amount:,.2f}',
            'customer_name': booking.customer_name,
            'booking_id': booking.pk,
            'refunds_url': f'{settings.FRONTEND_URL}/admin/refunds',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_payout_aging_staff_notification_email(payout):
    """Notifies every active staff account that a DriverPayout has sat unpaid (or, if it still
    needs verification, unverified) for a while - see payments.services.remind_aging_unpaid_payouts
    for the grace period. Staff-only, unlike send_payout_paid_email below: it's the recipient's
    own money and they'd rather just receive it than be told it's late, so this deliberately
    doesn't cc the driver/organization - the action needed (verify, then pay) is entirely on
    staff's side."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    booking = payout.booking
    recipient_name = payout.driver.full_name if payout.driver_id else payout.organization.name
    send_branded_email(
        subject=f'Payout still unpaid — SilverLake booking {booking.reference}',
        template_name='emails/payout_aging_staff_notification.html',
        context={
            'amount': f'{payout.amount:,.2f}',
            'recipient_name': recipient_name,
            'booking_id': booking.pk,
            'needs_verification': payout.needs_verification and not payout.is_verified,
            'payouts_url': f'{settings.FRONTEND_URL}/admin/payouts',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_payout_paid_email(payout):
    """Sent when a payout is marked paid - the recipient's one confirmation/receipt that the
    money actually went out, beyond checking their own account. The recipient is either the
    individual driver-partner who owns the vehicle, or the FleetPartner organization that does
    (see payments.models.DriverPayout) - whichever it is, this is their notification. No-ops if
    they have no email on file; swallowed silently on failure so a misconfigured SMTP server
    never blocks the payout from being marked paid."""
    if payout.driver_id:
        recipient_name, recipient_email = payout.driver.full_name, payout.driver.email
    else:
        recipient_name, recipient_email = payout.organization.name, payout.organization.contact_email
    if not recipient_email:
        return
    booking = payout.booking
    try:
        send_branded_email(
            subject=f'Your payout has been paid — SilverLake booking {booking.reference}',
            template_name='emails/payout_paid.html',
            context={
                'first_name': recipient_name.split()[0],
                'amount': f'{payout.amount:,.2f}',
                'booking_id': booking.pk,
                'customer_name': booking.customer_name,
                'reference': payout.payout_reference,
            },
            recipient_list=[recipient_email],
        )
    except Exception:
        pass


def send_payment_reminder_email(payment):
    """Sent when staff nudge a driver about a payment they declared (or a client declared on
    their behalf) but haven't yet confirmed receiving - see PaymentViewSet.remind. Swallowed
    silently on failure so a misconfigured SMTP server never blocks the reminder from being
    recorded as sent."""
    driver = payment.recorded_by_driver
    booking = payment.booking
    if not driver or not driver.email:
        return
    method_label = payment.get_method_display()
    try:
        send_branded_email(
            subject=f'Reminder: confirm a {method_label} payment — SilverLake booking {booking.reference}',
            template_name='emails/payment_reminder.html',
            context={
                'first_name': driver.full_name.split()[0],
                'amount': f'{payment.amount:,.2f}',
                'method_label': method_label,
                'customer_name': booking.customer_name,
                'booking_id': booking.pk,
                'driver_portal_url': f'{settings.FRONTEND_URL}/driver',
            },
            recipient_list=[driver.email],
        )
    except Exception:
        pass


def send_offline_payment_driver_confirmation_email(payment):
    """Confirms to the driver themselves that their confirmed cash/card payment went through,
    and (for cash) sets expectations that it needs admin verification before their payout is
    released. Swallowed silently on failure so a misconfigured SMTP server never blocks the
    payment from being confirmed."""
    driver = payment.recorded_by_driver
    booking = payment.booking
    if not driver or not driver.email:
        return
    method_label = payment.get_method_display()
    try:
        send_branded_email(
            subject=f'{method_label} payment recorded — SilverLake booking {booking.reference}',
            template_name='emails/offline_payment_driver_confirmation.html',
            context={
                'first_name': driver.full_name.split()[0],
                'amount': f'{payment.amount:,.2f}',
                'method_label': method_label,
                'customer_name': booking.customer_name,
                'booking_id': booking.pk,
                'balance_due': f'{booking.balance_due:,.2f}',
            },
            recipient_list=[driver.email],
        )
    except Exception:
        pass
