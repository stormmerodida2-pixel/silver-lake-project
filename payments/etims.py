"""KRA eTIMS: reporting SilverLake's own sales to KRA over OSCU (the KRA-hosted Online Sales
Control Unit - one JSON call per invoice) and keeping the signed receipt details KRA returns,
which have to be printed on the customer's receipt.

What SilverLake reports - only what it is itself the seller of:
- a booking whose money SilverLake collects (Booking.pays_owner_directly is False: its own cars,
  and partners' cars it collects for and pays out), once it is fully paid;
- a platform-fee invoice it bills an owner who is paid directly, once it is paid;
- a credit note for each refund issued on a booking it reported.
A booking paid straight to its owner is the owner's sale: they issue their own eTIMS invoice.
Nothing paid before eTIMS was switched on (EtimsSettings.live_since) is ever reported.

The background sweep (payments.scheduler) calls run_sweep(): it queues what is due, then sends
it. A send that fails keeps its invoice number and is retried with a growing delay, so a KRA
outage never blocks a payment. Field names follow KRA's OSCU specification v2.0 (April 2023),
sections 3.3.1.1 (selectInitOsdcInfo), 3.3.3.2 (saveItem) and 3.3.6.1 (saveTrnsSalesOsdc)."""
import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import requests
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from bookings.models import booking_reference

from .models import (
    EtimsInvoice,
    EtimsSettings,
    PaymentStatus,
    PlatformFeeInvoice,
    Refund,
    RefundStatus,
)

logger = logging.getLogger(__name__)

BASE_URLS = {
    'sandbox': 'https://etims-api-sbx.kra.go.ke/etims-api',
    'production': 'https://etims-api.kra.go.ke/etims-api',
}
# KRA's OSCU spec puts the API under /etims-api; its sign-up guide shows it at the host root.
# On a 404 (nothing processed) the other form is tried, and the one that answers is remembered.
_working_base = {}
TIMEOUT_SECONDS = 30
SEND_BATCH = 25
MAX_ATTEMPTS = 8  # then it waits for an admin (about a day of retries)
SUCCESS_CODES = ('000', '001')
# KRA already holds this invoice number: the earlier attempt reached KRA even though we never
# saw the reply. Resending can't help - an admin checks it on the eTIMS portal.
ALREADY_RECEIVED_CODES = ('921', '994')
REGISTRAR = ('SilverLake', 'SilverLake Car Rentals')

# Our three items, registered with KRA once (saveItem). Item code format per spec 4.19:
# country KE, product type 3 (service), packaging NT (net), quantity unit U, running number.
ITEMS = {
    'hire': ('KE3NTU0000001', 'Car hire'),
    'protection': ('KE3NTU0000002', 'Protection plan'),
    'fee': ('KE3NTU0000003', 'Platform service fee'),
}
PAYMENT_TYPE = {  # spec 4.11
    'cash': '01',
    'invoice': '02',  # a corporate account paying on credit terms
    'card': '05',
    'mpesa': '06',
    'bank_transfer': '07',
    'credit': '07',
    'manual': '07',
}
TAX_TYPES = tuple(EtimsSettings.TAX_TYPES)  # A..E
CENT = Decimal('0.01')


class EtimsError(Exception):
    """KRA answered with an error result code."""

    def __init__(self, code, message):
        super().__init__(f'{code}: {message}')
        self.code = code
        self.message = message


class EtimsUnreachable(Exception):
    """No usable answer from KRA (network down, timeout, not JSON)."""


def _money(value):
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


def tax_included(amount, rate):
    """eTIMS prices include tax: the tax inside a tax-inclusive amount."""
    if not rate:
        return Decimal('0.00')
    return _money(Decimal(amount) * Decimal(rate) / (Decimal(100) + Decimal(rate)))


def _kra_datetime(moment=None):
    return timezone.localtime(moment or timezone.now()).strftime('%Y%m%d%H%M%S')


def _post(row, path, body, with_key=True):
    """One call to KRA. KRA reads tin/bhfId/cmcKey from the body; they are also sent as headers,
    which some OSCU deployments expect."""
    headers = {'Content-Type': 'application/json', 'tin': row.kra_pin, 'bhfId': row.branch_id}
    payload = {'tin': row.kra_pin, 'bhfId': row.branch_id, **body}
    if with_key:
        headers['cmcKey'] = row.cmc_key
        payload['cmcKey'] = row.cmc_key
    try:
        response = _post_any_base(row.environment, path, payload, headers)
        reply = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise EtimsUnreachable(f'KRA eTIMS could not be reached ({type(exc).__name__}).') from exc
    if not isinstance(reply, dict) or 'resultCd' not in reply:
        raise EtimsUnreachable(f'KRA eTIMS sent an unexpected reply (HTTP {response.status_code}).')
    code = str(reply.get('resultCd'))
    if code not in SUCCESS_CODES:
        raise EtimsError(code, str(reply.get('resultMsg') or 'Unknown KRA eTIMS error'))
    data = reply.get('data') or {}
    # KRA's own samples carry stray spaces in some keys ("curRcptNo ").
    return {str(k).strip(): v for k, v in data.items()} if isinstance(data, dict) else data


def _post_any_base(environment, path, payload, headers):
    spec = BASE_URLS[environment]
    bases = [_working_base.get(environment, spec)]
    bases.append(spec.removesuffix('/etims-api') if bases[0] == spec else spec)
    for base in bases:
        response = requests.post(base + path, json=payload, headers=headers, timeout=TIMEOUT_SECONDS)
        if response.status_code != 404:
            _working_base[environment] = base
            return response
    return response


# --- Setup: initialize the device, register the items ------------------------------------------

def initialize_device(row):
    """selectInitOsdcInfo: activates the device KRA approved and returns the communication key
    that signs every later call. KRA issues it once per device."""
    try:
        data = _post(row, '/selectInitOsdcInfo', {'dvcSrlNo': row.device_serial}, with_key=False)
    except EtimsError as exc:
        if exc.code == '902':
            raise EtimsError(exc.code, 'KRA says this device is already initialized, so it will not issue '
                                       'the communication key again. If the key was lost, ask KRA to reset '
                                       'the device, or use a new device serial.') from exc
        raise
    info = data.get('info') or {}
    info = {str(k).strip(): v for k, v in info.items()}
    if not info.get('cmcKey'):
        raise EtimsUnreachable('KRA accepted the device but sent no communication key.')
    row.cmc_key = info['cmcKey']
    row.sdc_id = str(info.get('sdcId') or '')
    row.mrc_no = str(info.get('mrcNo') or '')
    row.initialized_at = timezone.now()
    row.items_registered = False
    row.save()


def register_items(row):
    """saveItem for each of our services, with the tax type set in Admin > KRA eTIMS. Safe to
    repeat: re-saving an item updates it."""
    for code, name in ITEMS.values():
        _post(row, '/saveItem', {
            'itemCd': code, 'itemClsCd': row.item_class_code, 'itemTyCd': '3', 'itemNm': name,
            'itemStdNm': None, 'orgnNatCd': 'KE', 'pkgUnitCd': 'NT', 'qtyUnitCd': 'U',
            'taxTyCd': row.tax_type, 'btchNo': None, 'bcd': None, 'dftPrc': 0, 'grpPrcL1': None,
            'grpPrcL2': None, 'grpPrcL3': None, 'grpPrcL4': None, 'grpPrcL5': None, 'addInfo': None,
            'sftyQty': None, 'isrcAplcbYn': 'N', 'useYn': 'Y',
            'regrId': REGISTRAR[0], 'regrNm': REGISTRAR[1], 'modrId': REGISTRAR[0], 'modrNm': REGISTRAR[1],
        })
    row.items_registered = True
    row.save(update_fields=['items_registered'])


# --- What goes on each invoice --------------------------------------------------------------------

@dataclass
class Line:
    item: str  # key of ITEMS
    name: str
    gross: Decimal  # before discount
    discount: Decimal = Decimal('0.00')

    @property
    def total(self):
        return self.gross - self.discount


def booking_lines(booking):
    """Splits a booking's total the way Booking.save built it: the hire (after the discount code
    and loyalty discount, shown as the line's discount) plus any protection plan."""
    discount = _money(booking.discount_amount) + _money(booking.loyalty_discount_amount)
    protection = _money(booking.protection_plan_amount)
    hire_total = _money(booking.total_amount) - protection
    days = booking.rental_days
    service = 'with driver' if booking.service_type == 'with_driver' else 'self-drive'
    lines = [Line('hire', f'Car hire - {booking.vehicle.name}, {days} day{"s" if days != 1 else ""} ({service})',
                  hire_total + discount, discount)]
    if protection > 0:
        lines.append(Line('protection', f'Protection plan - {booking.protection_plan.name}', protection))
    return lines


def invoice_lines(inv):
    if inv.kind == EtimsInvoice.Kind.BOOKING:
        return booking_lines(inv.booking)
    if inv.kind == EtimsInvoice.Kind.PLATFORM_FEE:
        fee = inv.platform_fee_invoice
        return [Line('fee', f'Platform service fee - {fee.period:%B %Y}', _money(fee.amount))]
    return [Line('hire', f'Refund - booking {booking_reference(inv.booking_id)}', _money(inv.amount))]


def _payment_type(inv):
    if inv.kind == EtimsInvoice.Kind.PLATFORM_FEE:
        payments = inv.platform_fee_invoice.payments.filter(status=PaymentStatus.SUCCESSFUL)
    else:
        payments = inv.booking.payments.filter(status=PaymentStatus.SUCCESSFUL)
    biggest = payments.values('method').annotate(total=models.Sum('amount')).order_by('-total').first()
    return PAYMENT_TYPE.get(biggest['method'], '07') if biggest else '07'


def build_sale(row, inv):
    """The saveTrnsSalesOsdc request body (without tin/bhfId/cmcKey, which _post adds)."""
    rate = row.tax_rate
    now = _kra_datetime()
    item_list, taxable = [], _money(0)
    for seq, line in enumerate(invoice_lines(inv), start=1):
        total, tax = _money(line.total), tax_included(line.total, rate)
        taxable += total
        discount_rate = _money(line.discount * 100 / line.gross) if line.gross else Decimal('0.00')
        item_list.append({
            'itemSeq': seq, 'itemCd': ITEMS[line.item][0], 'itemClsCd': row.item_class_code,
            'itemNm': line.name[:200], 'bcd': None, 'pkgUnitCd': 'NT', 'pkg': 1, 'qtyUnitCd': 'U', 'qty': 1,
            'prc': float(_money(line.gross)), 'splyAmt': float(_money(line.gross)),
            'dcRt': float(discount_rate), 'dcAmt': float(_money(line.discount)),
            'isrccCd': None, 'isrccNm': None, 'isrcRt': None, 'isrcAmt': None,
            'taxTyCd': row.tax_type, 'taxblAmt': float(total),
            # KRA's spec names this field totTaxAmt in its table and taxAmt in its own sample: both sent.
            'taxAmt': float(tax), 'totTaxAmt': float(tax), 'totAmt': float(total),
        })
    total_tax = tax_included(taxable, rate)
    by_type = {t: (taxable if t == row.tax_type else 0, total_tax if t == row.tax_type else 0) for t in TAX_TYPES}
    credit = inv.kind == EtimsInvoice.Kind.CREDIT_NOTE
    body = {
        'trdInvcNo': _trader_invoice_no(inv), 'invcNo': inv.invoice_no,
        'orgInvcNo': inv.original.invoice_no if credit else 0,
        'custTin': inv.customer_pin or None, 'custNm': (inv.customer_name or None),
        'salesTyCd': 'N', 'rcptTyCd': 'R' if credit else 'S', 'pmtTyCd': _payment_type(inv),
        'salesSttsCd': '02', 'cfmDt': now, 'salesDt': now[:8], 'stockRlsDt': None,
        'cnclReqDt': None, 'cnclDt': None, 'rfdDt': now if credit else None, 'rfdRsnCd': '06' if credit else None,
        'totItemCnt': len(item_list),
        **{f'taxblAmt{t}': float(v[0]) for t, v in by_type.items()},
        **{f'taxRt{t}': float(EtimsSettings.TAX_TYPES[t][1]) for t in TAX_TYPES},
        **{f'taxAmt{t}': float(v[1]) for t, v in by_type.items()},
        'totTaxblAmt': float(taxable), 'totTaxAmt': float(total_tax), 'totAmt': float(taxable),
        'prchrAcptcYn': 'N', 'remark': None,
        'regrId': REGISTRAR[0], 'regrNm': REGISTRAR[1], 'modrId': REGISTRAR[0], 'modrNm': REGISTRAR[1],
        'receipt': {
            'custTin': inv.customer_pin or None, 'custMblNo': _customer_phone(inv), 'rcptPbctDt': now,
            'trdeNm': 'SilverLake', 'adrs': 'Kisumu, Kenya', 'topMsg': 'SilverLake Car Rentals',
            'btmMsg': 'Thank you', 'prchrAcptcYn': 'N',
        },
        'itemList': item_list,
    }
    return body, taxable, total_tax


def _trader_invoice_no(inv):
    if inv.kind == EtimsInvoice.Kind.PLATFORM_FEE:
        return inv.platform_fee_invoice.number
    ref = booking_reference(inv.booking_id)
    return f'{ref}-R' if inv.kind == EtimsInvoice.Kind.CREDIT_NOTE else ref


def _customer_phone(inv):
    if inv.booking_id:
        return inv.booking.customer_phone or None
    return None


# --- Queueing what is due -----------------------------------------------------------------------

def _booking_customer(booking):
    if booking.corporate_account_id:
        return booking.corporate_account.name, booking.corporate_account.kra_pin
    return booking.customer_name, ''


def _fee_customer(fee):
    if fee.organization_id:
        return fee.organization.name, fee.organization.kra_pin
    return fee.driver.full_name, ''


def _create(row, **fields):
    """Adds one invoice with the next number for this environment. The settings row is locked
    so two sweeps can't hand out the same number."""
    with transaction.atomic():
        EtimsSettings.objects.select_for_update().get(pk=row.pk)
        last = EtimsInvoice.objects.filter(environment=row.environment).aggregate(n=models.Max('invoice_no'))['n']
        try:
            with transaction.atomic():
                return EtimsInvoice.objects.create(environment=row.environment, invoice_no=(last or 0) + 1, **fields)
        except IntegrityError:
            return None  # already queued (by another sweep)


def queue_due_invoices(row):
    """Creates a pending EtimsInvoice for every sale that became due since eTIMS went live."""
    from bookings.models import Booking

    env, since = row.environment, row.live_since
    created = 0

    bookings = (
        Booking.objects.filter(
            pays_owner_directly=False, total_amount__gt=0,
            payments__status=PaymentStatus.SUCCESSFUL, payments__updated_at__gte=since,
        )
        .exclude(etims_invoices__environment=env, etims_invoices__kind=EtimsInvoice.Kind.BOOKING)
        .select_related('corporate_account', 'vehicle', 'protection_plan')
        .distinct()
    )
    for booking in bookings:
        if booking.balance_due > 0:
            continue
        name, pin = _booking_customer(booking)
        if _create(row, kind=EtimsInvoice.Kind.BOOKING, booking=booking, customer_name=name[:60],
                   customer_pin=pin, amount=_money(booking.total_amount)):
            created += 1

    fees = (
        PlatformFeeInvoice.objects.filter(
            is_cancelled=False, amount__gt=0,
            payments__status=PaymentStatus.SUCCESSFUL, payments__created_at__gte=since,
        )
        .exclude(etims_invoices__environment=env)
        .select_related('organization', 'driver')
        .distinct()
    )
    for fee in fees:
        if fee.balance_due > 0:
            continue
        name, pin = _fee_customer(fee)
        if _create(row, kind=EtimsInvoice.Kind.PLATFORM_FEE, platform_fee_invoice=fee, customer_name=name[:60],
                   customer_pin=pin, amount=_money(fee.amount)):
            created += 1

    refunds = (
        Refund.objects.filter(status=RefundStatus.ISSUED, issued_at__gte=since, amount__gt=0)
        .filter(booking__etims_invoices__environment=env, booking__etims_invoices__kind=EtimsInvoice.Kind.BOOKING,
                booking__etims_invoices__status=EtimsInvoice.Status.SENT)
        .exclude(etims_invoices__environment=env)
        .select_related('booking__corporate_account')
        .distinct()
    )
    for refund in refunds:
        sale = refund.booking.etims_invoices.get(environment=env, kind=EtimsInvoice.Kind.BOOKING)
        if _create(row, kind=EtimsInvoice.Kind.CREDIT_NOTE, booking=refund.booking, refund=refund, original=sale,
                   customer_name=sale.customer_name, customer_pin=sale.customer_pin,
                   amount=min(_money(refund.amount), sale.amount)):
            created += 1
    return created


# --- Sending ------------------------------------------------------------------------------------

def send_invoice(inv, row):
    """Sends one invoice; records KRA's receipt details, or the error and when to try again."""
    body, taxable, tax = build_sale(row, inv)
    inv.attempts += 1
    inv.tax_amount = tax
    try:
        data = _post(row, '/saveTrnsSalesOsdc', body)
    except EtimsError as exc:
        if exc.code in ALREADY_RECEIVED_CODES:
            inv.status = EtimsInvoice.Status.NEEDS_REVIEW
            inv.last_error = (f'KRA already has invoice number {inv.invoice_no} ({exc.message}). Check it on the '
                              f'eTIMS portal, then mark it sent.')[:255]
        else:
            _schedule_retry(inv, f'KRA refused it - {exc.code}: {exc.message}')
    except EtimsUnreachable as exc:
        _schedule_retry(inv, str(exc))
    else:
        inv.status = EtimsInvoice.Status.SENT
        inv.receipt_no = str(data.get('curRcptNo') or '')
        inv.total_receipt_no = str(data.get('totRcptNo') or '')
        inv.internal_data = str(data.get('intrlData') or '')
        inv.signature = str(data.get('rcptSign') or '')
        inv.kra_datetime = str(data.get('sdcDateTime') or '')
        inv.sdc_id, inv.mrc_no = row.sdc_id, row.mrc_no
        inv.sent_at = timezone.now()
        inv.last_error = ''
    inv.save()
    return inv.status == EtimsInvoice.Status.SENT


def _schedule_retry(inv, error):
    inv.last_error = error[:255]
    if inv.attempts >= MAX_ATTEMPTS:
        inv.status = EtimsInvoice.Status.NEEDS_REVIEW
        return
    inv.status = EtimsInvoice.Status.FAILED
    inv.next_attempt_at = timezone.now() + min(timedelta(minutes=2 ** inv.attempts), timedelta(hours=6))
    logger.warning('KRA eTIMS invoice %s not sent (attempt %s): %s', inv.invoice_no, inv.attempts, error)


def send_pending(row, limit=SEND_BATCH):
    due = (
        EtimsInvoice.objects.filter(
            environment=row.environment,
            status__in=(EtimsInvoice.Status.PENDING, EtimsInvoice.Status.FAILED),
            next_attempt_at__lte=timezone.now(),
        )
        .select_related('booking__vehicle', 'booking__protection_plan', 'platform_fee_invoice', 'original')
        .order_by('invoice_no')[:limit]
    )
    sent = 0
    for inv in due:
        sent += send_invoice(inv, row)
    return sent


def run_sweep():
    """Called by the background scheduler every tick."""
    row = EtimsSettings.current()
    if not row or not row.can_send():
        return 0
    queue_due_invoices(row)
    return send_pending(row)


def retry_now(inv):
    """Admin's Retry: back in the queue, for the next sweep tick."""
    inv.status = EtimsInvoice.Status.PENDING
    inv.attempts = 0
    inv.next_attempt_at = timezone.now()
    inv.save(update_fields=['status', 'attempts', 'next_attempt_at'])


# --- Printed on receipts --------------------------------------------------------------------------

def sent_sale_for(booking):
    """The booking's KRA invoice for the receipt, if one was sent in the current environment."""
    row = EtimsSettings.current()
    if not row:
        return None
    return booking.etims_invoices.filter(
        environment=row.environment, kind=EtimsInvoice.Kind.BOOKING, status=EtimsInvoice.Status.SENT,
    ).first()


def qr_data_uri(text, scale=4):
    """A PNG QR code as a data: URI, for the PDF receipt - drawn with reportlab's QR encoder
    (already installed for the PDFs) and Pillow, so no extra package."""
    import base64
    from io import BytesIO

    from PIL import Image
    from reportlab.graphics.barcode.qrencoder import QRCode, QRErrorCorrectLevel

    qr = QRCode(None, QRErrorCorrectLevel.M)
    qr.addData(text)
    qr.make()
    count, border = qr.getModuleCount(), 4
    size = (count + border * 2) * scale
    image = Image.new('1', (size, size), 1)
    pixels = image.load()
    for r in range(count):
        for c in range(count):
            if qr.isDark(r, c):
                for dy in range(scale):
                    for dx in range(scale):
                        pixels[(c + border) * scale + dx, (r + border) * scale + dy] = 0
    buffer = BytesIO()
    image.save(buffer, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode()
