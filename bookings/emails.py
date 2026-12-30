from django.contrib.auth import get_user_model
from django.utils import timezone

from core.email_utils import send_branded_email
from notifications.sms import send_sms

User = get_user_model()


def send_driver_booking_sms(booking):
    """SMS companion to send_driver_booking_notification() below - same trigger, same no-op/
    swallow-on-failure rules, just a different channel. SMS is genuinely more likely to actually
    reach a driver quickly than email, so this isn't redundant with it."""
    driver = booking.driver
    if not driver or not driver.phone_number:
        return
    try:
        send_sms(
            driver.phone_number,
            f'New SilverLake booking! {booking.customer_name} booked your {booking.vehicle.name} '
            f'for {booking.rental_days} day(s) from {booking.start_date.strftime("%d %b")}. '
            f'Open the driver app to acknowledge.',
        )
    except Exception:
        pass


def send_driver_booking_notification(booking):
    """Notifies the assigned driver the moment an online customer books them - not gated on
    payment, so the driver finds out as soon as it happens and can acknowledge it from their
    dashboard. Called from BookingViewSet.perform_create(); never called for a driver's own
    walk-up bookings (see DriverOnsiteBookingCreateView). No-ops if the driver has no email on
    file. Swallowed silently on failure so a misconfigured SMTP server never blocks the booking
    from being created."""
    driver = booking.driver
    if not driver or not driver.email:
        return

    try:
        from django.conf import settings
        portal_url = f'{settings.FRONTEND_URL}/driver'

        send_branded_email(
            subject='New booking - please review - SilverLake Car Rentals',
            template_name='emails/driver_booking_notice.html',
            context={
                'driver_name': driver.full_name,
                'booking': booking,
                'vehicle_name': booking.vehicle.name,
                'portal_url': portal_url,
            },
            recipient_list=[driver.email],
        )
    except Exception:
        pass


def send_booking_cancelled_email(booking):
    """Sent whenever a booking is cancelled, whether by the customer themselves or by staff -
    previously there was no notification at all, so a staff-initiated cancellation would leave
    the customer finding out only by checking 'My Bookings'. Also sent to the account holder
    (whoever actually paid) when this trip was booked for someone else - see
    Booking._send_confirmation_email for the same reasoning. Swallowed silently on failure so a
    misconfigured SMTP server never blocks the cancellation."""
    try:
        subject = f'Your SilverLake booking {booking.reference} has been cancelled'
        base_context = {
            'booking_id': booking.pk,
            'vehicle_name': booking.vehicle.name,
            'amount_paid': f'{booking.amount_paid:,.2f}' if booking.amount_paid > 0 else None,
        }

        if booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/booking_cancelled.html',
                context={**base_context, 'first_name': booking.customer_name.split()[0]},
                recipient_list=[booking.customer_email],
            )

        if booking.user.email and booking.user.email != booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/booking_cancelled.html',
                context={
                    **base_context,
                    'first_name': booking.user.first_name.split()[0] if booking.user.first_name else 'there',
                    'booked_for_name': booking.customer_name,
                },
                recipient_list=[booking.user.email],
            )
    except Exception:
        pass


def send_booking_balance_reminder_email(booking):
    """Nudges the assigned driver that this booking still has an outstanding balance - see
    core.views.AdminBookingViewSet.remind_balance. No-ops if the driver has no email on file. Swallowed
    silently on failure so a misconfigured SMTP server never blocks the reminder from being
    recorded as sent."""
    driver = booking.driver
    if not driver or not driver.email:
        return
    try:
        from django.conf import settings
        send_branded_email(
            subject=f'Reminder: outstanding balance on booking {booking.reference}',
            template_name='emails/booking_balance_reminder.html',
            context={
                'driver_name': driver.full_name,
                'booking': booking,
                'customer_name': booking.customer_name,
                'balance_due': f'{booking.balance_due:,.2f}',
                'portal_url': f'{settings.FRONTEND_URL}/driver',
            },
            recipient_list=[driver.email],
        )
    except Exception:
        pass


def send_payment_escalation_staff_notification_email(booking, reasons):
    """Sent once per booking, by the automated reminder sweep (see
    payments.services.escalate_stuck_bookings), when a payment/deposit issue has sat unresolved
    for days despite the driver already being auto-reminded - staff need to step in and chase it
    directly rather than waiting for the driver to act on their own. `reasons` is a list of
    short human-readable strings (e.g. "a declared payment is still unconfirmed") describing
    what's actually still outstanding, since more than one can apply at once."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    from django.conf import settings

    send_branded_email(
        subject=f'Needs attention: booking {booking.reference} — unresolved payment for days',
        template_name='emails/payment_escalation_staff_notification.html',
        context={
            'booking_id': booking.pk,
            'customer_name': booking.customer_name,
            'driver_name': booking.driver.full_name if booking.driver_id else 'No driver assigned',
            'reasons': reasons,
            'bookings_url': f'{settings.FRONTEND_URL}/admin/bookings',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_acknowledgment_overdue_staff_notification_email(booking):
    """Sent once per booking, by the automated escalation sweep (see
    bookings.services.escalate_unacknowledged_bookings), when the assigned driver hasn't
    acknowledged an online booking within its deadline (see Booking.acknowledgment_deadline) -
    the customer is waiting to find out their driver has actually seen the booking, so staff
    need to step in and chase it directly (call the driver, or reassign) rather than the
    booking silently sitting unacknowledged until someone happens to notice."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    from urllib.parse import quote

    from django.conf import settings

    send_branded_email(
        subject=f'Needs attention: driver hasn\'t acknowledged booking {booking.reference}',
        template_name='emails/acknowledgment_overdue_staff_notification.html',
        context={
            'booking_id': booking.pk,
            'customer_name': booking.customer_name,
            'driver_name': booking.driver.full_name if booking.driver_id else 'No driver assigned',
            'deadline': timezone.localtime(booking.acknowledgment_deadline).strftime('%d %b %Y, %H:%M'),
            # Pre-filters the admin Bookings list to this exact booking, so staff land
            # straight on the row that needs a replacement driver instead of having to
            # search for it themselves - reassigning is just changing the driver dropdown
            # right there in the list, no separate edit screen needed.
            'bookings_url': f'{settings.FRONTEND_URL}/admin/bookings?search={quote(booking.customer_name)}',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_trip_completed_email(booking):
    """Sends a review request email to the customer on trip completion."""
    try:
        from django.conf import settings
        send_branded_email(
            subject=f'How was your ride with SilverLake? (Booking {booking.reference})',
            template_name='emails/trip_completed.html',
            context={
                'first_name': booking.customer_name.split()[0],
                'vehicle_name': booking.vehicle.name,
                'review_url': f'{settings.FRONTEND_URL}/account/bookings',
            },
            recipient_list=[booking.customer_email] if booking.customer_email else [],
        )
    except Exception:
        pass


def send_review_reminder_email(booking):
    """One-time follow-up sent to a customer who hasn't left a review a few days after their trip
    completed (see bookings.services.send_review_reminders). No-ops if the account somehow has no
    customer_email on file, same as send_trip_completed_email. Swallowed silently on failure so a
    misconfigured SMTP server never blocks the reminder sweep."""
    if not booking.customer_email:
        return
    try:
        from django.conf import settings
        send_branded_email(
            subject=f'Got a minute? Tell us about your SilverLake trip (Booking {booking.reference})',
            template_name='emails/review_reminder.html',
            context={
                'first_name': booking.customer_name.split()[0],
                'vehicle_name': booking.vehicle.name,
                'review_url': f'{settings.FRONTEND_URL}/account/bookings',
            },
            recipient_list=[booking.customer_email],
        )
    except Exception:
        pass


def send_waitlist_vehicle_available_email(entry):
    """Sent once (see bookings.services.notify_waitlist_for_freed_dates) when a vehicle a
    customer was waitlisted for opens up for their requested dates. Purely a heads-up - it's not
    a hold, so whoever actually books first still wins. No-ops if the account somehow has no
    email on file. Swallowed silently on failure so a misconfigured SMTP server never blocks the
    waitlist entry from being marked notified."""
    if not entry.user.email:
        return
    try:
        from django.conf import settings

        send_branded_email(
            subject=f'{entry.vehicle.name} is now available for your dates - SilverLake Car Rentals',
            template_name='emails/waitlist_vehicle_available.html',
            context={
                'first_name': entry.user.first_name.split()[0] if entry.user.first_name else 'there',
                'vehicle_name': entry.vehicle.name,
                'start_date': entry.start_date,
                'end_date': entry.end_date,
                'booking_url': f'{settings.FRONTEND_URL}/book?vehicle={entry.vehicle_id}',
            },
            recipient_list=[entry.user.email],
        )
    except Exception:
        pass


def send_driver_assigned_email(booking):
    """Sent whenever a booking's driver is set or changed after creation (see
    core.views.AdminBookingViewSet.perform_update) - the initial auto-assigned driver at booking
    creation is already surfaced in Booking._send_confirmation_email's own "Driver" row, so this
    is specifically for a driver appearing or changing afterwards (e.g. a reassignment), which
    previously only showed up in the admin audit log with no customer-facing signal at all. Also
    sent to the account holder (whoever actually paid) when this trip was booked for someone
    else, same reasoning as Booking._send_confirmation_email. Swallowed silently on failure so a
    misconfigured SMTP server never blocks the reassignment itself."""
    if not booking.driver_id:
        return
    try:
        from django.conf import settings

        driver = booking.driver
        subject = f'A driver has been assigned to your booking {booking.reference} - SilverLake Car Rentals'
        base_context = {
            'booking_id': booking.pk,
            'vehicle_name': booking.vehicle.name,
            'driver_name': driver.full_name,
            'driver_phone': driver.phone_number,
            'start_date': booking.start_date.strftime('%d %b %Y'),
            'end_date': booking.end_date.strftime('%d %b %Y'),
            'bookings_url': f'{settings.FRONTEND_URL}/account/bookings',
        }

        if booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/driver_assigned.html',
                context={**base_context, 'first_name': booking.customer_name.split()[0]},
                recipient_list=[booking.customer_email],
            )

        if booking.user.email and booking.user.email != booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/driver_assigned.html',
                context={
                    **base_context,
                    'first_name': booking.user.first_name.split()[0] if booking.user.first_name else 'there',
                    'booked_for_name': booking.customer_name,
                },
                recipient_list=[booking.user.email],
            )
    except Exception:
        pass


def send_booking_dates_changed_email(booking, old_start_date, old_end_date):
    """Sent whenever Booking.change_dates() succeeds - also to the account holder (whoever
    actually paid) when this trip was booked for someone else, same reasoning as
    Booking._send_confirmation_email. Swallowed silently on failure so a misconfigured SMTP
    server never blocks the date change itself."""
    try:
        from django.conf import settings

        from payments.models import RefundStatus

        has_pending_refund = hasattr(booking, 'refund') and booking.refund.status == RefundStatus.PENDING
        subject = f'Booking {booking.reference} dates updated - SilverLake Car Rentals'
        base_context = {
            'booking_id': booking.pk,
            'vehicle_name': booking.vehicle.name,
            'old_start_date': old_start_date.strftime('%d %b %Y'),
            'old_end_date': old_end_date.strftime('%d %b %Y'),
            'new_start_date': booking.start_date.strftime('%d %b %Y'),
            'new_end_date': booking.end_date.strftime('%d %b %Y'),
            'total_amount': f'{booking.total_amount:,.2f}',
            'balance_due': f'{booking.balance_due:,.2f}',
            'refund_amount': f'{booking.refund.amount:,.2f}' if has_pending_refund else None,
            'bookings_url': f'{settings.FRONTEND_URL}/account/bookings',
        }

        if booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/booking_dates_changed.html',
                context={**base_context, 'first_name': booking.customer_name.split()[0]},
                recipient_list=[booking.customer_email],
            )

        if booking.user.email and booking.user.email != booking.customer_email:
            send_branded_email(
                subject=subject, template_name='emails/booking_dates_changed.html',
                context={
                    **base_context,
                    'first_name': booking.user.first_name.split()[0] if booking.user.first_name else 'there',
                    'booked_for_name': booking.customer_name,
                },
                recipient_list=[booking.user.email],
            )
    except Exception:
        pass


def send_corporate_account_confirmed_email(booking):
    """Sent once, from Booking.confirm_corporate_account() - deliberately its own template
    rather than reusing booking_confirmed.html, since that one's "deposit received"/"balance
    due before pickup" wording doesn't apply here (payment arrives later via invoice, not
    upfront). Swallowed silently on failure so a misconfigured SMTP server never blocks the
    booking from being confirmed."""
    if not booking.customer_email:
        return
    try:
        from django.conf import settings

        service_label = 'Book with Driver' if booking.service_type == 'with_driver' else 'Self Drive'
        send_branded_email(
            subject=f'Booking Confirmed — SilverLake Car Rentals {booking.reference}',
            template_name='emails/corporate_account_confirmed.html',
            context={
                'first_name': booking.customer_name.split()[0],
                'booking_id': booking.pk,
                'vehicle_name': booking.vehicle.name,
                'service_type': service_label,
                'driver_name': booking.driver.full_name if booking.driver else None,
                'start_date': booking.start_date.strftime('%d %b %Y'),
                'end_date': booking.end_date.strftime('%d %b %Y'),
                'pickup_location': booking.pickup_location,
                'corporate_account_name': booking.corporate_account.name,
                'corporate_account_reference': booking.corporate_account_reference,
                'total_amount': f'{booking.total_amount:,.2f}',
                'bookings_url': f'{settings.FRONTEND_URL}/account/bookings',
            },
            recipient_list=[booking.customer_email],
        )
    except Exception:
        pass


def send_corporate_invoice_aging_staff_notification_email(booking):
    """Notifies every active staff account that a corporate-account booking's balance has sat
    unpaid well past the normal invoice-clears-weeks-later lag (see
    bookings.services.remind_aging_corporate_invoices) - CorporateAccount is deliberately
    unbounded credit, so without this, a growing unpaid balance has zero automated visibility
    at all, unlike every other form of money owed in this app."""
    staff_emails = list(
        User.objects.filter(is_staff=True, is_active=True).exclude(email='').values_list('email', flat=True)
    )
    if not staff_emails:
        return

    from django.conf import settings

    send_branded_email(
        subject=f'Corporate invoice still outstanding — SilverLake booking {booking.reference}',
        template_name='emails/corporate_invoice_aging_staff_notification.html',
        context={
            'booking_id': booking.pk,
            'corporate_account_name': booking.corporate_account.name,
            'corporate_account_reference': booking.corporate_account_reference,
            'balance_due': f'{booking.balance_due:,.2f}',
            'end_date': booking.end_date.strftime('%d %b %Y'),
            'bookings_url': f'{settings.FRONTEND_URL}/admin/bookings',
        },
        recipient_list=[settings.DEFAULT_FROM_EMAIL],
        bcc=staff_emails,
    )


def send_pickup_reminder_sms(booking):
    """SMS companion to send_pickup_reminder_email() below - same trigger (see
    bookings.services.send_pickup_reminders), same swallow-on-failure rule, just a different
    channel. SMS is genuinely more likely to actually be seen the day before a trip than email,
    so this is not redundant with it."""
    try:
        send_sms(
            booking.customer_phone,
            f'Hi {booking.customer_name.split()[0]}, your SilverLake pickup is tomorrow! '
            f'{booking.vehicle.name} from {booking.pickup_location}. See you then.',
        )
    except Exception:
        pass


def send_pickup_reminder_email(booking):
    """Sent once per booking, the day before pickup (see
    bookings.services.send_pickup_reminders) - reduces no-shows by making sure the trip is
    front-of-mind the day before it starts. Also sent to the account holder (whoever actually
    paid) when this trip was booked for someone else, same reasoning as
    Booking._send_confirmation_email. Swallowed silently on failure so a misconfigured SMTP
    server never blocks the reminder sweep."""
    try:
        subject = f'Reminder: your SilverLake pickup is tomorrow - booking {booking.reference}'
        base_context = {
            'booking_id': booking.pk,
            'vehicle_name': booking.vehicle.name,
            'pickup_location': booking.pickup_location,
            'start_date': booking.start_date.strftime('%d %b %Y'),
        }

        if booking.customer_email:
            send_branded_email(
                subject=subject,
                template_name='emails/pickup_reminder.html',
                context={**base_context, 'first_name': booking.customer_name.split()[0]},
                recipient_list=[booking.customer_email],
            )

        if booking.user.email and booking.user.email != booking.customer_email:
            send_branded_email(
                subject=subject,
                template_name='emails/pickup_reminder.html',
                context={
                    **base_context,
                    'first_name': booking.user.first_name.split()[0] if booking.user.first_name else 'there',
                    'booked_for_name': booking.customer_name,
                },
                recipient_list=[booking.user.email],
            )
    except Exception:
        pass



def _unpaid_followup_details(booking):
    from django.conf import settings

    from .services import STALE_PENDING_BOOKING_THRESHOLD

    release_at = timezone.localtime(booking.created_at + STALE_PENDING_BOOKING_THRESHOLD)
    return {
        'pay_url': f'{settings.FRONTEND_URL}/pay/{booking.customer_token}',
        'deposit': f'{booking.deposit_amount - booking.amount_paid:,.0f}',
        'dates': f'{booking.start_date:%d %b}' if booking.start_date == booking.end_date
        else f'{booking.start_date:%d %b} - {booking.end_date:%d %b}',
        'release_at': f'{release_at:%H:%M}',
        'release_day': 'today' if release_at.date() == timezone.localdate() else f'{release_at:%a %d %b}',
    }


def send_unpaid_booking_sms(booking, final=False):
    """Follow-up for a booking whose deposit hasn't been paid (see
    bookings.services.send_unpaid_booking_followups), with the no-login payment link. Swallowed
    on failure like every other SMS here."""
    try:
        d = _unpaid_followup_details(booking)
        first_name = booking.customer_name.split()[0]
        if final:
            text = (
                f'Hi {first_name}, last reminder: your SilverLake booking {booking.reference} '
                f'({booking.vehicle.name}, {d["dates"]}) is released at {d["release_at"]} {d["release_day"]} '
                f'unless the KES {d["deposit"]} deposit is paid. Pay here: {d["pay_url"]}'
            )
        else:
            text = (
                f'Hi {first_name}, your SilverLake booking {booking.reference} ({booking.vehicle.name}, '
                f'{d["dates"]}) is not confirmed yet. Pay the KES {d["deposit"]} deposit to secure it: '
                f'{d["pay_url"]}'
            )
        send_sms(booking.customer_phone, text)
    except Exception:
        pass


def send_unpaid_booking_email(booking, final=False):
    """Email companion to send_unpaid_booking_sms(); also goes to the account holder when the
    trip was booked for someone else, like the other booking emails. Swallowed on failure."""
    try:
        d = _unpaid_followup_details(booking)
        subject = (
            f'Last reminder: booking {booking.reference} is released at {d["release_at"]} {d["release_day"]}'
            if final else f'Your SilverLake booking {booking.reference} is not confirmed yet'
        )
        context = {
            **d, 'final': final, 'reference': booking.reference, 'vehicle_name': booking.vehicle.name,
            'pickup_location': booking.pickup_location, 'total_amount': f'{booking.total_amount:,.0f}',
        }
        recipients = []
        if booking.customer_email:
            recipients.append((booking.customer_email, booking.customer_name.split()[0]))
        if booking.user.email and booking.user.email != booking.customer_email:
            recipients.append((booking.user.email, booking.user.first_name.split()[0] if booking.user.first_name else 'there'))
        for email, first_name in recipients:
            send_branded_email(
                subject=subject, template_name='emails/unpaid_booking_followup.html',
                context={**context, 'first_name': first_name}, recipient_list=[email],
            )
    except Exception:
        pass
