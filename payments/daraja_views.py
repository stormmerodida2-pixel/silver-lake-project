"""Admin > M-Pesa (Daraja): a platform superadmin enters the company's Safaricom Daraja keys and
where prompted payments go, tests them, and switches M-Pesa prompts on - instead of editing
server environment variables. Like Rentipay's platform_daraja_settings. See
payments.models.MpesaSettings and payments.mpesa.active_config."""
import logging
import re

from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_admin_action
from core.permissions import IsPlatformSuperAdmin

from . import mpesa
from .models import MpesaSettings

logger = logging.getLogger(__name__)

SECRET_FIELDS = ('consumer_key', 'consumer_secret', 'passkey')
PLAIN_FIELDS = ('environment', 'shortcode', 'pay_to_bank', 'paybill_number', 'account_number', 'bank_name')
# Kenyan bank account numbers run to 16 digits; M-Pesa carried a 13-digit one whole on Rentipay.
ACCOUNT_NUMBER_MAX = 20


def _masked(value):
    """'Set (…a1b2)' style hint so a superadmin can tell which key is saved without seeing it."""
    return f'…{value[-4:]}' if value and len(value) > 8 else ('set' if value else '')


def _callback_url(request):
    """Where Safaricom reports payments - worked out from this server's own public address, like
    Rentipay (admins never type it): MPESA_CALLBACK_URL if the server sets one, else the address the
    admin reached this page through. Behind nginx that's the public https:// host - production
    settings trust X-Forwarded-Proto and nginx forwards Host."""
    from decouple import config

    return config('MPESA_CALLBACK_URL', default='').strip() or request.build_absolute_uri('/api/payments/mpesa/callback/')


def refresh_callback_url(row, request):
    """Keeps the saved callback address current - called before every test."""
    url = _callback_url(request)
    if row.callback_url != url:
        row.callback_url = url
        row.save(update_fields=['callback_url'])


def _data(row, request):
    active = mpesa.active_config()
    return {
        'environment': row.environment,
        'shortcode': row.shortcode,
        'consumer_key_hint': _masked(row.consumer_key),
        'consumer_secret_set': bool(row.consumer_secret),
        'passkey_set': bool(row.passkey),
        'callback_url': row.callback_url or _callback_url(request),
        'pay_to_bank': row.pay_to_bank,
        'paybill_number': row.paybill_number,
        'account_number': row.account_number,
        'bank_name': row.bank_name,
        'is_enabled': row.is_enabled,
        'is_complete': row.is_complete(),
        'last_tested_at': row.last_tested_at,
        'last_test_ok': row.last_test_ok,
        'last_error': row.last_error,
        'updated_at': row.updated_at,
        'updated_by': (row.updated_by.get_full_name() or row.updated_by.email) if row.updated_by_id else None,
        # What payments actually run on right now - the saved keys once they're complete,
        # otherwise the server's MPESA_* environment variables.
        'active_source': active.source,
        'prompts_live': active.can_prompt(),
    }


def _validate(row, turning_on=False):
    errors = {}
    if row.environment not in MpesaSettings.Environment.values:
        errors['environment'] = 'Choose sandbox or production.'
    if row.shortcode and not re.fullmatch(r'\d{5,7}', row.shortcode):
        errors['shortcode'] = 'The short code is 5 to 7 digits.'
    if row.environment == 'production' and not row.callback_url.startswith('https://'):
        errors['environment'] = (
            f"Safaricom only reports live payments to HTTPS addresses, and this server's address is "
            f'{row.callback_url}. Use the live https:// site, or set MPESA_CALLBACK_URL on the server.'
        )
    # Checked once something is entered; leaving them blank is allowed (prompts just can't go live
    # until they're filled in - see MpesaSettings.is_complete).
    if row.pay_to_bank and (row.paybill_number or row.account_number):
        if not re.fullmatch(r'\d{5,7}', row.paybill_number or ''):
            errors['paybill_number'] = "Enter the bank's Paybill number, e.g. 400200."
        account = re.sub(r'\s', '', row.account_number or '')
        if not account or len(account) > ACCOUNT_NUMBER_MAX or not account.isalnum():
            errors['account_number'] = f'Enter the account number (letters and digits, up to {ACCOUNT_NUMBER_MAX}).'
    # The switch is on by default and only takes effect once the keys pass Test connection (see
    # mpesa.admin_config), so it's only refused when someone explicitly turns it back on too early.
    if turning_on and not row.is_complete():
        errors['is_enabled'] = 'Fill in every field above before switching M-Pesa prompts on.'
    elif turning_on and not row.last_test_ok:
        errors['is_enabled'] = 'Run Test connection successfully before switching M-Pesa prompts on.'
    return errors


class AdminMpesaSettingsView(APIView):
    permission_classes = [IsPlatformSuperAdmin]

    def get(self, request):
        return Response(_data(MpesaSettings.load(), request))

    def patch(self, request):
        row = MpesaSettings.load()
        changed = []
        for field in PLAIN_FIELDS + ('is_enabled',):
            if field in request.data:
                value = request.data[field]
                if field in ('pay_to_bank', 'is_enabled'):
                    value = value in (True, 'true', 'True', '1', 1)
                else:
                    value = str(value or '').strip()
                    if field == 'account_number':
                        value = re.sub(r'\s', '', value)
                if getattr(row, field) != value:
                    setattr(row, field, value)
                    changed.append(field)
        # Secrets are write-only: left blank, the saved one stays.
        for field in SECRET_FIELDS:
            value = str(request.data.get(field) or '').strip()
            if value:
                setattr(row, field, value)
                changed.append(field)
        if any(f in changed for f in ('environment', 'shortcode', *SECRET_FIELDS)):
            # New keys haven't been proven yet: prompts pause until they pass Test connection
            # (mpesa.admin_config), so clients never see a Pay now that can't work.
            row.last_test_ok = False
            row.last_tested_at = None
            row.last_error = ''
        row.callback_url = _callback_url(request)
        errors = _validate(row, turning_on='is_enabled' in changed and row.is_enabled)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)
        row.updated_by = request.user
        row.save()
        if changed:
            # Field names only - never the values, so no key ever lands in the audit log.
            log_admin_action(request, 'mpesa_settings.update', row, detail=', '.join(sorted(set(changed))))
        return Response(_data(row, request))


class AdminMpesaTestConnectionView(APIView):
    """Asks Safaricom for an access token with the saved keys - proves the consumer key/secret and
    environment are right, without moving any money."""

    permission_classes = [IsPlatformSuperAdmin]

    def post(self, request):
        row = MpesaSettings.load()
        refresh_callback_url(row, request)
        if not (row.consumer_key and row.consumer_secret):
            return Response({'detail': 'Save the consumer key and secret first.'}, status=status.HTTP_400_BAD_REQUEST)
        row.last_tested_at = timezone.now()
        try:
            mpesa.get_access_token(mpesa.admin_config(row))
        except Exception as exc:
            logger.warning('Daraja connection test failed: %s', exc)
            row.last_test_ok = False
            row.last_error = (
                'Safaricom refused these keys. Check the consumer key and secret, and that the '
                'environment (sandbox/production) matches the Daraja app.'
            )
        else:
            row.last_test_ok = True
            row.last_error = ''
        row.save(update_fields=['last_tested_at', 'last_test_ok', 'last_error'])
        log_admin_action(request, 'mpesa_settings.test_connection', row, detail='ok' if row.last_test_ok else 'failed')
        return Response(_data(row, request))


class AdminMpesaTestPromptView(APIView):
    """Sends a real KES 1 prompt with the saved keys to a phone the superadmin types - the live
    check that a payment actually reaches the configured Paybill/bank account. Works before
    prompts are switched on for clients. Not recorded against any booking."""

    permission_classes = [IsPlatformSuperAdmin]

    def post(self, request):
        from .invoices import InvoiceError, normalize_phone

        row = MpesaSettings.load()
        refresh_callback_url(row, request)
        cfg = mpesa.admin_config(row)
        cfg.enabled = True  # a test is allowed before switching prompts on for clients
        if not cfg.can_prompt():
            return Response(
                {'detail': 'Save every field (keys, callback address and where payments go) first.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            phone = normalize_phone(request.data.get('phone_number', ''))
        except InvoiceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = mpesa.initiate_stk_push(phone, 1, 'SILVERLAKE-TEST', 'Test prompt', cfg=cfg)
        except Exception as exc:
            logger.warning('Daraja test prompt failed: %s', exc)
            return Response(
                {'detail': 'Safaricom did not accept the prompt. Run Test connection, then check the '
                           'short code, passkey and callback address.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        log_admin_action(request, 'mpesa_settings.test_prompt', row, detail=f'KES 1 to …{phone[-3:]}')
        destination = (f'Paybill {cfg.paybill_number}, account {cfg.account_number}'
                       if cfg.pay_to_bank else f'short code {cfg.shortcode}')
        return Response({
            'detail': f'Prompt sent. Enter the M-Pesa PIN on that phone - KES 1 goes to {destination}.',
            'checkout_request_id': result.get('CheckoutRequestID', ''),
        })
