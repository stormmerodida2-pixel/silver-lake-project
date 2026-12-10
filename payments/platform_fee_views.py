"""Monthly platform-fee invoices (payments.platform_fees):
- Admin > Platform Fees: a platform admin sees every owner's invoices, generates a month, records
  a manual payment, cancels, keeps an overdue owner's cars listed, sends a reminder; a fleet
  partner's own staff see and pay only their own.
- Driver portal > Platform Fees: a driver-partner sees and pays their own.
Paying sends an M-Pesa prompt to the owner's phone, into SilverLake's own account."""
from datetime import datetime

from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.audit import log_admin_action
from core.permissions import IsSupportStaff, get_user_organization
from core.utils import parse_amount
from drivers.permissions import IsDriverUser

from . import platform_fees
from .models import PlatformFeeInvoice


def invoice_data(invoice):
    return {
        'id': invoice.id, 'number': invoice.number,
        'owner_type': 'organization' if invoice.organization_id else 'driver',
        'owner_name': invoice.owner_name, 'period': invoice.period, 'amount': invoice.amount,
        'amount_paid': invoice.amount_paid, 'balance_due': invoice.balance_due, 'due_date': invoice.due_date,
        'status': invoice.status, 'keep_listed': invoice.keep_listed, 'issued_at': invoice.issued_at,
        'last_reminded_at': invoice.last_reminded_at,
        'lines': [
            {'booking_id': line.booking_id, 'vehicle_name': line.booking.vehicle.name,
             'end_date': line.booking.end_date, 'fare': line.fare, 'fee_percent': line.fee_percent,
             'fee_amount': line.fee_amount, 'protection_plan_amount': line.protection_plan_amount,
             'amount': line.amount}
            for line in invoice.lines.select_related('booking__vehicle')
        ],
        'payments': [
            {'id': p.id, 'method': p.get_method_display(), 'amount': p.amount, 'status': p.status,
             'receipt': p.mpesa_receipt_number, 'note': p.note, 'created_at': p.created_at}
            for p in invoice.payments.all()
        ],
    }


def _error(exc):
    return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class _FeeInvoiceMixin:
    def list(self, request):
        queryset = self.get_queryset()
        wanted = request.query_params.get('status', '').strip()
        rows = [invoice_data(i) for i in queryset]
        if wanted:
            rows = [r for r in rows if r['status'] == wanted]
        return Response(rows)

    def retrieve(self, request, pk=None):
        return Response(invoice_data(self.get_object()))

    @action(detail=True, methods=['post'])
    def pay(self, request, pk=None):
        invoice = self.get_object()
        try:
            amount = request.data.get('amount')
            payment = platform_fees.prompt_payment(
                invoice, request.data.get('phone_number', ''), None if amount in (None, '') else parse_amount(amount),
            )
        except (platform_fees.FeeError, ValueError) as exc:
            return _error(exc)
        return Response({'payment_id': payment.id, 'status': payment.status}, status=status.HTTP_202_ACCEPTED)

    @action(detail=True, methods=['get'], url_path='payments/(?P<payment_id>[0-9]+)')
    def payment_status(self, request, pk=None, payment_id=None):
        invoice = self.get_object()
        payment = get_object_or_404(invoice.payments, pk=payment_id)
        platform_fees.check_fee_payment_while_polling(payment)
        return Response({'status': payment.status, 'balance_due': invoice.balance_due})


def _is_platform_superadmin(user):
    return user.is_superuser and get_user_organization(user) is None


class AdminPlatformFeeViewSet(_FeeInvoiceMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsSupportStaff]

    def get_queryset(self):
        queryset = PlatformFeeInvoice.objects.select_related('organization', 'driver')
        organization = get_user_organization(self.request.user)
        if organization is not None:
            return queryset.filter(organization=organization)
        return queryset

    def _platform_only(self, request):
        if not _is_platform_superadmin(request.user):
            return Response({'detail': 'Only a SilverLake admin can do this.'}, status=status.HTTP_403_FORBIDDEN)
        return None

    @action(detail=False, methods=['post'])
    def generate(self, request):
        """Bills a month now (default: last month) instead of waiting for the 1st."""
        if refused := self._platform_only(request):
            return refused
        period = None
        if request.data.get('period'):
            try:
                period = datetime.strptime(request.data['period'], '%Y-%m').date()
            except ValueError:
                return _error('Choose the month as YYYY-MM.')
        created = platform_fees.generate_invoices(period)
        log_admin_action(request, 'platform_fee.generate', 'platform fees', detail=f'{len(created)} invoice(s)')
        return Response({'created': len(created), 'invoices': [invoice_data(i) for i in created]})

    @action(detail=True, methods=['post'], url_path='record-payment')
    def record_payment(self, request, pk=None):
        if refused := self._platform_only(request):
            return refused
        invoice = self.get_object()
        try:
            platform_fees.record_manual_payment(
                invoice, parse_amount(request.data.get('amount')), request.data.get('reference', ''), request.user,
            )
        except (platform_fees.FeeError, ValueError) as exc:
            return _error(exc)
        log_admin_action(request, 'platform_fee.record_payment', invoice, detail=f"KES {request.data.get('amount')}")
        return Response(invoice_data(invoice))

    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        if refused := self._platform_only(request):
            return refused
        invoice = self.get_object()
        invoice.is_cancelled = True
        invoice.save(update_fields=['is_cancelled'])
        log_admin_action(request, 'platform_fee.cancel', invoice)
        return Response(invoice_data(invoice))

    @action(detail=True, methods=['post'], url_path='keep-listed')
    def keep_listed(self, request, pk=None):
        if refused := self._platform_only(request):
            return refused
        invoice = self.get_object()
        invoice.keep_listed = request.data.get('keep_listed') in (True, 'true', '1', 1)
        invoice.save(update_fields=['keep_listed'])
        log_admin_action(request, 'platform_fee.keep_listed', invoice, detail=str(invoice.keep_listed))
        return Response(invoice_data(invoice))

    @action(detail=True, methods=['post'])
    def remind(self, request, pk=None):
        if get_user_organization(request.user) is not None:
            return Response({'detail': 'Only a SilverLake admin can do this.'}, status=status.HTTP_403_FORBIDDEN)
        invoice = self.get_object()
        from django.utils import timezone

        platform_fees._tell_owner(invoice, reminder=True)
        invoice.last_reminded_at = timezone.now()
        invoice.save(update_fields=['last_reminded_at'])
        return Response(invoice_data(invoice))


class DriverPlatformFeeViewSet(_FeeInvoiceMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    permission_classes = [IsDriverUser]

    def get_queryset(self):
        return PlatformFeeInvoice.objects.filter(driver=self.request.user.driver_profile).select_related('driver')
