"""Admin > KRA eTIMS: a platform superadmin enters SilverLake's KRA PIN and the device KRA
approved, initializes it once, and switches invoice sending on - then watches what was sent and
retries anything that failed. See payments.etims and payments.models.EtimsSettings."""
import logging
import re

from django.db import models
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_admin_action
from core.permissions import IsPlatformSuperAdmin
from core.validators import KRA_PIN_RE

from . import etims
from .models import EtimsInvoice, EtimsSettings

logger = logging.getLogger(__name__)

# The device's identity: KRA ties the communication key to these, and issues it only once.
DEVICE_FIELDS = ('environment', 'kra_pin', 'branch_id', 'device_serial')
ITEM_FIELDS = ('tax_type', 'item_class_code')


def _data(row):
    counts = dict(
        EtimsInvoice.objects.filter(environment=row.environment).values_list('status').annotate(n=models.Count('id'))
    )
    return {
        'environment': row.environment,
        'kra_pin': row.kra_pin,
        'branch_id': row.branch_id,
        'device_serial': row.device_serial,
        'tax_type': row.tax_type,
        'tax_types': [{'value': k, 'label': v[0]} for k, v in EtimsSettings.TAX_TYPES.items()],
        'item_class_code': row.item_class_code,
        'is_initialized': row.is_initialized(),
        'initialized_at': row.initialized_at,
        'sdc_id': row.sdc_id,
        'mrc_no': row.mrc_no,
        'items_registered': row.items_registered,
        'is_enabled': row.is_enabled,
        'live_since': row.live_since,
        'sending': row.can_send(),
        'last_error': row.last_error,
        'counts': {s: counts.get(s, 0) for s in EtimsInvoice.Status.values},
        'updated_at': row.updated_at,
        'updated_by': (row.updated_by.get_full_name() or row.updated_by.email) if row.updated_by_id else None,
    }


def _validate(row):
    errors = {}
    if row.environment not in EtimsSettings.Environment.values:
        errors['environment'] = 'Choose sandbox or production.'
    if row.kra_pin and not KRA_PIN_RE.match(row.kra_pin):
        errors['kra_pin'] = 'Enter the KRA PIN like P051234567X (11 characters).'
    if not re.fullmatch(r'\d{2}', row.branch_id or ''):
        errors['branch_id'] = 'The branch ID is two digits - 00 for the head office.'
    if len(row.device_serial) > 100:
        errors['device_serial'] = 'The device serial is at most 100 characters.'
    if row.tax_type not in EtimsSettings.TAX_TYPES:
        errors['tax_type'] = 'Choose a tax type.'
    if not re.fullmatch(r'\d{4,10}', row.item_class_code or ''):
        errors['item_class_code'] = 'The item classification code is 4 to 10 digits.'
    return errors


def _kra_message(exc):
    if isinstance(exc, etims.EtimsError):
        return f'KRA said: {exc.message} (code {exc.code}).'
    return str(exc)


class AdminEtimsSettingsView(APIView):
    permission_classes = [IsPlatformSuperAdmin]

    def get(self, request):
        return Response(_data(EtimsSettings.load()))

    def patch(self, request):
        row = EtimsSettings.load()
        changed = []
        for field in DEVICE_FIELDS + ITEM_FIELDS:
            if field in request.data:
                value = str(request.data[field] or '').strip()
                if field == 'kra_pin':
                    value = value.upper()
                if getattr(row, field) != value:
                    setattr(row, field, value)
                    changed.append(field)
        errors = _validate(row)
        device_changed = [f for f in changed if f in DEVICE_FIELDS]
        if device_changed and row.is_initialized() and not request.data.get('reset_device'):
            errors['device'] = (
                'This device is already initialized with KRA. Changing the PIN, branch, device serial '
                'or environment drops its communication key, and KRA will not issue it again for the '
                'same device. Confirm to go ahead.'
            )
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        if device_changed:
            row.cmc_key = ''
            row.sdc_id = row.mrc_no = ''
            row.initialized_at = None
            row.items_registered = False
            row.is_enabled = False
            row.live_since = None
        elif any(f in changed for f in ITEM_FIELDS) and row.is_initialized():
            row.items_registered = False

        if 'is_enabled' in request.data:
            turning_on = request.data['is_enabled'] in (True, 'true', 'True', '1', 1)
            if turning_on and not row.is_initialized():
                return Response({'is_enabled': 'Initialize the device first.'}, status=status.HTTP_400_BAD_REQUEST)
            if turning_on != row.is_enabled:
                row.is_enabled = turning_on
                changed.append('is_enabled')
                if turning_on and row.live_since is None:
                    row.live_since = timezone.now()  # from now on - history is never reported

        row.updated_by = request.user
        row.last_error = ''
        row.save()
        # Items must carry the current tax type before anything is sent with it.
        if row.is_initialized() and not row.items_registered:
            try:
                etims.register_items(row)
            except (etims.EtimsError, etims.EtimsUnreachable) as exc:
                row.last_error = f'Could not register the items with KRA. {_kra_message(exc)}'[:255]
                row.save(update_fields=['last_error'])
        if changed:
            log_admin_action(request, 'etims_settings.update', row, detail=', '.join(sorted(set(changed))))
        return Response(_data(row))


class AdminEtimsInitializeView(APIView):
    """Activates the KRA-approved device (selectInitOsdcInfo) and registers our items."""

    permission_classes = [IsPlatformSuperAdmin]

    def post(self, request):
        row = EtimsSettings.load()
        if not row.has_details():
            return Response({'detail': 'Save the KRA PIN, branch ID and device serial first.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if row.is_initialized():
            return Response({'detail': 'This device is already initialized.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            etims.initialize_device(row)
            etims.register_items(row)
        except (etims.EtimsError, etims.EtimsUnreachable) as exc:
            logger.warning('eTIMS initialization failed: %s', exc)
            row.last_error = _kra_message(exc)[:255]
            row.save(update_fields=['last_error'])
            log_admin_action(request, 'etims_settings.initialize', row, detail='failed')
            return Response({**_data(row), 'detail': row.last_error}, status=status.HTTP_502_BAD_GATEWAY)
        row.last_error = ''
        row.save(update_fields=['last_error'])
        log_admin_action(request, 'etims_settings.initialize', row, detail='ok')
        return Response(_data(row))


def _invoice_data(inv):
    return {
        'id': inv.id,
        'invoice_no': inv.invoice_no,
        'kind': inv.kind,
        'kind_label': inv.get_kind_display(),
        'source': inv.source_label,
        'booking_id': inv.booking_id,
        'customer_name': inv.customer_name,
        'customer_pin': inv.customer_pin,
        'amount': inv.amount,
        'tax_amount': inv.tax_amount,
        'status': inv.status,
        'status_label': inv.get_status_display(),
        'attempts': inv.attempts,
        'next_attempt_at': inv.next_attempt_at,
        'last_error': inv.last_error,
        'receipt_no': inv.control_unit_invoice_no,
        'verify_url': inv.verify_url,
        'created_at': inv.created_at,
        'sent_at': inv.sent_at,
    }


class AdminEtimsInvoiceListView(APIView):
    permission_classes = [IsPlatformSuperAdmin]

    def get(self, request):
        row = EtimsSettings.load()
        qs = EtimsInvoice.objects.filter(environment=row.environment).select_related('platform_fee_invoice')
        wanted = request.query_params.get('status')
        if wanted in EtimsInvoice.Status.values:
            qs = qs.filter(status=wanted)
        return Response({'results': [_invoice_data(inv) for inv in qs[:100]]})


class AdminEtimsInvoiceActionView(APIView):
    """retry: back in the queue. mark_checked: an admin confirmed on the eTIMS portal that KRA
    has it (after 'KRA already has invoice number N')."""

    permission_classes = [IsPlatformSuperAdmin]

    def post(self, request, pk, action):
        inv = EtimsInvoice.objects.filter(pk=pk).first()
        if inv is None:
            return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
        if inv.status == EtimsInvoice.Status.SENT:
            return Response({'detail': 'This invoice is already with KRA.'}, status=status.HTTP_400_BAD_REQUEST)
        if action == 'retry':
            etims.retry_now(inv)
        elif action == 'mark_checked':
            inv.status = EtimsInvoice.Status.SENT
            inv.sent_at = timezone.now()
            who = request.user.get_full_name() or request.user.email
            inv.last_error = f'Confirmed on the KRA eTIMS portal by {who}.'[:255]
            inv.save(update_fields=['status', 'sent_at', 'last_error'])
        else:
            return Response({'detail': 'Unknown action.'}, status=status.HTTP_400_BAD_REQUEST)
        log_admin_action(request, f'etims_invoice.{action}', inv, detail=str(inv.invoice_no))
        return Response(_invoice_data(inv))
