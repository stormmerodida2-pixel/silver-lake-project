"""Invoice endpoints - staff (raise, send, prompt) and the client's no-login invoice link.
See payments.invoices for the rules."""
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes, throttle_classes
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from bookings.models import Booking
from core.audit import log_admin_action
from core.permissions import IsSupportStaff, get_user_organization
from core.utils import parse_amount

from . import invoices
from .models import Invoice, Payment
from .serializers import InvoiceSerializer, PublicInvoiceSerializer
from .services import check_while_polling


def _error(exc):
    return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


def _optional_amount(raw):
    if raw in (None, ''):
        return None
    return parse_amount(raw)


class AdminInvoiceViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Staff raise and send invoices for bookings they can see - a FleetPartner's own staff only
    for their own fleet's bookings, same scoping as AdminBookingViewSet."""

    serializer_class = InvoiceSerializer
    permission_classes = [IsSupportStaff]

    def get_queryset(self):
        queryset = Invoice.objects.select_related('booking__vehicle', 'created_by')
        organization = get_user_organization(self.request.user)
        if organization is not None:
            queryset = queryset.filter(booking__vehicle__owner=organization)
        booking_id = self.request.query_params.get('booking', '').strip()
        if booking_id:
            queryset = queryset.filter(booking_id=booking_id)
        return queryset

    def create(self, request):
        bookings = Booking.objects.all()
        organization = get_user_organization(request.user)
        if organization is not None:
            bookings = bookings.filter(vehicle__owner=organization)
        booking = get_object_or_404(bookings, pk=request.data.get('booking'))
        try:
            invoice = invoices.create_invoice(
                booking, user=request.user,
                amount=_optional_amount(request.data.get('amount')),
                due_date=request.data.get('due_date') or None,
                phone_number=request.data.get('phone_number', '').strip(),
                email=request.data.get('email', '').strip(),
                note=request.data.get('note', '').strip(),
            )
        except (invoices.InvoiceError, ValueError) as exc:
            return _error(exc)
        log_admin_action(request, 'invoice.create', booking, detail=f'{invoice.number} KES {invoice.amount}')
        return Response(InvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)

    def _contact_update(self, invoice, request):
        """Each send action can carry a corrected phone/email, saved before sending."""
        fields = []
        if 'phone_number' in request.data and request.data['phone_number'].strip():
            invoice.phone_number = invoices.normalize_phone(request.data['phone_number'])
            fields.append('phone_number')
        if 'email' in request.data and request.data['email'].strip():
            invoice.email = request.data['email'].strip()
            fields.append('email')
        if fields:
            invoice.save(update_fields=fields)

    def _active(self, invoice):
        if invoice.is_cancelled:
            raise invoices.InvoiceError('This invoice was cancelled. Make a new one instead.')

    @action(detail=True, methods=['post'], url_path='send-sms')
    def send_sms(self, request, pk=None):
        invoice = self.get_object()
        try:
            self._active(invoice)
            self._contact_update(invoice, request)
            invoices.send_invoice_sms(invoice)
        except invoices.InvoiceError as exc:
            return _error(exc)
        log_admin_action(request, 'invoice.send_sms', invoice.booking, detail=invoice.number)
        return Response(InvoiceSerializer(invoice).data)

    @action(detail=True, methods=['post'], url_path='send-email')
    def send_email(self, request, pk=None):
        invoice = self.get_object()
        try:
            self._active(invoice)
            self._contact_update(invoice, request)
            invoices.send_invoice_email(invoice)
        except invoices.InvoiceError as exc:
            return _error(exc)
        log_admin_action(request, 'invoice.send_email', invoice.booking, detail=invoice.number)
        return Response(InvoiceSerializer(invoice).data)

    @action(detail=True, methods=['post'])
    def whatsapp(self, request, pk=None):
        """Marks it sent and hands back the wa.me link for the browser to open - WhatsApp itself
        does the sending from the staff member's own phone/WhatsApp Web."""
        invoice = self.get_object()
        try:
            self._active(invoice)
            self._contact_update(invoice, request)
        except invoices.InvoiceError as exc:
            return _error(exc)
        if not invoice.phone_number:
            return _error('Add the client\'s phone number first.')
        invoice.mark_sent('whatsapp')
        log_admin_action(request, 'invoice.send_whatsapp', invoice.booking, detail=invoice.number)
        return Response({**InvoiceSerializer(invoice).data, 'whatsapp_url': invoices.whatsapp_link(invoice)})

    @action(detail=True, methods=['post'])
    def prompt(self, request, pk=None):
        """Staff sending the M-Pesa PIN prompt straight to the client's phone (e.g. while on a
        call with them). Not counted against the public link's hourly prompt cap."""
        invoice = self.get_object()
        try:
            self._active(invoice)
            self._contact_update(invoice, request)
            payment = invoices.prompt_payment(
                invoice, amount=_optional_amount(request.data.get('amount')), limit_per_hour=False,
            )
        except (invoices.InvoiceError, ValueError) as exc:
            return _error(exc)
        log_admin_action(
            request, 'invoice.prompt', invoice.booking, detail=f'{invoice.number} KES {payment.amount}',
        )
        return Response({'payment_id': payment.id, 'status': payment.status}, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=['get'], url_path='payments/(?P<payment_id>[0-9]+)')
    def payment_status(self, request, pk=None, payment_id=None):
        invoice = self.get_object()
        payment = get_object_or_404(Payment, pk=payment_id, invoice=invoice)
        check_while_polling(payment)
        payment.refresh_from_db()
        return Response({'status': payment.status, 'balance_due': invoice.balance_due, 'receipt': payment.mpesa_receipt_number})

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        invoice = self.get_object()
        invoice.is_cancelled = True
        invoice.save(update_fields=['is_cancelled'])
        log_admin_action(request, 'invoice.cancel', invoice.booking, detail=invoice.number)
        return Response(InvoiceSerializer(invoice).data)

    @action(detail=True, methods=['get'])
    def pdf(self, request, pk=None):
        return _pdf_response(self.get_object())


def _pdf_response(invoice):
    response = HttpResponse(invoices.invoice_pdf(invoice), content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="{invoice.number}.pdf"'
    return response


def _public_invoice(token):
    """An expired or cancelled link is a plain 404, the same as one that never existed."""
    invoice = get_object_or_404(Invoice.objects.select_related('booking__vehicle'), token=token)
    if invoice.is_link_expired:
        raise Http404('This invoice link has expired.')
    return invoice


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([ScopedRateThrottle])
def public_invoice_detail(request, token):
    return Response(PublicInvoiceSerializer(_public_invoice(token)).data)


public_invoice_detail.cls.throttle_scope = 'token-payment-view'


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
@throttle_classes([ScopedRateThrottle])
def public_invoice_pay(request, token):
    """Pay now: an M-Pesa prompt to the number typed, or (left blank) the number on the
    invoice - which the page only ever shows masked."""
    invoice = _public_invoice(token)
    try:
        payment = invoices.prompt_payment(
            invoice, phone_number=request.data.get('phone_number', '').strip(),
            amount=_optional_amount(request.data.get('amount')),
        )
    except (invoices.InvoiceError, ValueError) as exc:
        return _error(exc)
    return Response({'payment_id': payment.id, 'status': payment.status}, status=status.HTTP_202_ACCEPTED)


public_invoice_pay.cls.throttle_scope = 'mpesa-stk'


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([ScopedRateThrottle])
def public_invoice_payment_status(request, token, payment_id):
    invoice = _public_invoice(token)
    payment = get_object_or_404(Payment, pk=payment_id, invoice=invoice)
    check_while_polling(payment)
    payment.refresh_from_db()
    return Response({'status': payment.status, 'balance_due': invoice.balance_due, 'receipt': payment.mpesa_receipt_number})


public_invoice_payment_status.cls.throttle_scope = 'token-payment-view'


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@throttle_classes([ScopedRateThrottle])
def public_invoice_pdf(request, token):
    return _pdf_response(_public_invoice(token))


public_invoice_pdf.cls.throttle_scope = 'token-receipt-view'
