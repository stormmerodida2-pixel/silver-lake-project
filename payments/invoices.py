"""Invoices for clients - modelled on Rentipay's tenant invoices (rentals/invoices.py there).

Staff raise a numbered invoice for a booking (SL-INV-2026-0001), type or confirm the client's
phone number and email, and send it by SMS, email (with the PDF attached) or WhatsApp. The client
opens a private no-login link (FRONTEND_URL/invoice/<token>) that shows the trip and what's owed.
When Daraja is configured, Pay now sends an M-Pesa PIN prompt to their phone and the money lands
in the company Paybill/bank account (see payments.mpesa.pays_to_bank); staff can also fire that
prompt from the admin side. Without Daraja, the page shows the Paybill details to pay manually.
"""
import logging
import re
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from urllib.parse import quote

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.dateparse import parse_date

from . import mpesa
from .models import Invoice, Payment, PaymentStatus
from .services import PaymentValidationError, _normalize_mpesa_phone, initiate_stk_push_payment

logger = logging.getLogger(__name__)

# Pay now can prompt any number the visitor types, so a leaked link mustn't be able to pester
# strangers: at most this many prompts per invoice an hour (DRF's 'mpesa-stk' throttle limits
# each IP on top of this).
PROMPTS_PER_INVOICE_PER_HOUR = 5

# Largest single STK amount Safaricom accepts for a customer.
MAX_PROMPT_AMOUNT = Decimal('250000')

_MPESA_PHONE_PATTERN = re.compile(r'^254[17]\d{8}$')


class InvoiceError(Exception):
    """A business-rule failure with a message safe to show the person who caused it."""


def normalize_phone(raw):
    """'0712 345 678', '+254712345678', '712345678' -> '254712345678'; raises InvoiceError if it
    isn't a Kenyan mobile number."""
    phone = _normalize_mpesa_phone(raw)
    if not _MPESA_PHONE_PATTERN.match(phone):
        raise InvoiceError('Enter a Safaricom number, like 0712 345 678.')
    return phone


def masked_phone(phone):
    """'254712345678' -> '0712 ••• 678': enough for the client to recognise their own number on
    the public page, not enough for anyone else to use it."""
    if not phone or len(phone) < 12:
        return ''
    local = '0' + phone[3:]
    return f'{local[:4]} ••• {local[-3:]}'


def create_invoice(booking, user=None, amount=None, due_date=None, phone_number='', email='', note=''):
    """A new invoice for what the booking still owes (or `amount`), sent to the booking's own
    contact details unless others are given."""
    if booking.status == 'cancelled':
        raise InvoiceError('This booking is cancelled - there is nothing to invoice.')
    balance = max(booking.balance_due, Decimal('0'))
    amount = balance if amount in (None, '') else Decimal(amount)
    if amount <= 0:
        raise InvoiceError('This booking is fully paid - there is nothing to invoice.')
    phone = normalize_phone(phone_number) if phone_number else (booking.customer_phone or '')
    if isinstance(due_date, str):
        parsed = parse_date(due_date.strip()) if due_date.strip() else None
        if due_date.strip() and parsed is None:
            raise InvoiceError('Enter the due date as YYYY-MM-DD.')
        due_date = parsed
    return Invoice.objects.create(
        booking=booking, amount=amount, due_date=due_date or default_due_date(booking),
        phone_number=phone, email=email or booking.customer_email or '', note=note[:200], created_by=user,
    )


def default_due_date(booking):
    """Corporate accounts get 14 days; anyone else pays before pickup (or within 3 days if the
    trip has already started)."""
    today = timezone.localdate()
    if booking.bills_via_invoice:
        return today + timedelta(days=14)
    if booking.start_date > today:
        return booking.start_date
    return today + timedelta(days=3)


def invoice_text(invoice):
    """The SMS/WhatsApp message carrying the link."""
    booking = invoice.booking
    first_name = (booking.customer_name or 'there').split()[0]
    amount = f'KES {invoice.balance_due:,.0f}'
    due = f', due {invoice.due_date:%a %d %b}' if invoice.due_date else ''
    return (
        f'Hi {first_name}, your SilverLake Car Rentals invoice {invoice.number} for '
        f'{booking.vehicle.name} ({booking.start_date:%d %b} - {booking.end_date:%d %b}): {amount}{due}. '
        f'View and pay: {invoice.url}'
    )


def whatsapp_link(invoice):
    phone = invoice.phone_number or ''
    return f'https://wa.me/{phone}?text={quote(invoice_text(invoice))}'


def document_context(invoice):
    booking = invoice.booking
    from core.email_utils import LOGO_PATH

    return {
        'invoice': invoice,
        'booking': booking,
        'vehicle': booking.vehicle,
        'payments': booking.payments.filter(status=PaymentStatus.SUCCESSFUL).order_by('created_at'),
        'issued_at': invoice.created_at,
        'logo_uri': LOGO_PATH,
        'paybill_number': settings.COMPANY_PAYBILL_NUMBER,
        'paybill_account': settings.COMPANY_PAYBILL_ACCOUNT,
        'pay_url': invoice.url,
    }


def invoice_pdf(invoice):
    """The invoice as PDF bytes - same engine and look as the booking receipt."""
    from xhtml2pdf import pisa

    from bookings.receipts import _link_callback

    html = render_to_string('invoices/invoice.html', document_context(invoice))
    buffer = BytesIO()
    pisa.CreatePDF(html, dest=buffer, link_callback=_link_callback)
    return buffer.getvalue()


def send_invoice_sms(invoice):
    if not invoice.phone_number:
        raise InvoiceError('Add the client\'s phone number first.')
    from notifications.sms import send_sms

    try:
        send_sms(invoice.phone_number, invoice_text(invoice))
    except Exception as exc:
        logger.exception('Could not SMS invoice %s', invoice.pk)
        raise InvoiceError('The SMS didn\'t go. Send it on WhatsApp or by email instead.') from exc
    invoice.mark_sent('sms')


def send_invoice_email(invoice):
    if not invoice.email:
        raise InvoiceError('Add the client\'s email address first.')
    from core.email_utils import send_branded_email

    booking = invoice.booking
    attachments = []
    try:
        attachments.append((f'{invoice.number}.pdf', invoice_pdf(invoice), 'application/pdf'))
    except Exception:  # the email still goes, with the link, if the PDF can't be made
        logger.exception('Could not make the PDF for invoice %s', invoice.pk)
    try:
        send_branded_email(
            subject=f'Invoice {invoice.number} from SilverLake Car Rentals - KES {invoice.balance_due:,.0f}',
            template_name='emails/invoice.html',
            context={
                'first_name': (booking.customer_name or 'there').split()[0],
                'invoice': invoice,
                'booking': booking,
                'vehicle_name': booking.vehicle.name,
                'amount': f'{invoice.balance_due:,.2f}',
                'pay_url': invoice.url,
                'paybill_number': settings.COMPANY_PAYBILL_NUMBER,
                'paybill_account': settings.COMPANY_PAYBILL_ACCOUNT,
            },
            recipient_list=[invoice.email],
            attachments=attachments,
        )
    except Exception as exc:
        logger.exception('Could not email invoice %s', invoice.pk)
        raise InvoiceError('The email didn\'t go. Try again, or send it by SMS or WhatsApp.') from exc
    invoice.mark_sent('email')


def prompt_payment(invoice, phone_number='', amount=None, limit_per_hour=True):
    """Sends an M-Pesa PIN prompt for this invoice to `phone_number` (blank: the number on the
    invoice). `amount` defaults to everything still owed. Returns the Payment."""
    if invoice.is_link_expired:
        raise InvoiceError('This invoice is no longer active. Ask SilverLake for a new one.')
    if not mpesa.prompts_configured():
        raise InvoiceError(
            'M-Pesa prompts aren\'t switched on yet. Pay from the M-Pesa menu: '
            f'Paybill {settings.COMPANY_PAYBILL_NUMBER}, Account No. {settings.COMPANY_PAYBILL_ACCOUNT}.'
        )
    phone = normalize_phone(phone_number or invoice.phone_number)
    balance = invoice.balance_due
    if balance <= 0:
        raise InvoiceError('This invoice is already paid. Thank you!')
    amount = balance if amount in (None, '') else Decimal(str(amount)).quantize(Decimal('1'))
    if amount < 1 or amount > MAX_PROMPT_AMOUNT:
        raise InvoiceError(f'Enter an amount between KES 1 and KES {MAX_PROMPT_AMOUNT:,.0f}.')
    if limit_per_hour and Payment.objects.filter(
        invoice=invoice, created_at__gte=timezone.now() - timedelta(hours=1),
    ).count() >= PROMPTS_PER_INVOICE_PER_HOUR:
        raise InvoiceError(
            'Too many payment prompts for now. Please try again in an hour, or pay from the M-Pesa menu.'
        )
    try:
        payment, _ = initiate_stk_push_payment(invoice.booking, phone, amount, invoice=invoice)
    except PaymentValidationError as exc:
        raise InvoiceError(str(exc)) from exc
    return payment
