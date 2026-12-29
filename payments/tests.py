import sys
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from bookings.models import BookingStatus
from bookings.tests import make_booking, make_vehicle
from core.models import ClientErrorReport, StaffOrganization
from drivers.models import Driver
from fleet.models import FleetPartner

from .models import CashDeposit, DriverPayout, Payment, PaymentMethod, PaymentStatus, Refund
from .services import (
    PaymentValidationError,
    confirm_offline_payment,
    declare_offline_payment,
    initiate_payout_disbursement,
    initiate_refund_disbursement,
    initiate_stk_push_payment,
)

User = get_user_model()

REAL_SECRET = 'test-callback-secret'


def set_company_paybill(paybill='400200', account='01101465587001', bank='Co-operative Bank of Kenya'):
    """SilverLake's own payment details, as an admin enters them in Admin > M-Pesa (Daraja) >
    Where payments go - nothing is hardcoded any more."""
    from .models import MpesaSettings

    row = MpesaSettings.load()
    row.pay_to_bank, row.paybill_number, row.account_number, row.bank_name = True, paybill, account, bank
    row.save()
    return row


def callback_body(checkout_request_id, result_code=0, receipt='NLJ7RT61SV'):
    body = {
        'Body': {
            'stkCallback': {
                'CheckoutRequestID': checkout_request_id,
                'ResultCode': result_code,
            }
        }
    }
    if result_code == 0:
        body['Body']['stkCallback']['CallbackMetadata'] = {
            'Item': [{'Name': 'MpesaReceiptNumber', 'Value': receipt}]
        }
    return body


class MpesaCallbackSecurityTests(APITestCase):
    """A forged callback shouldn't be able to mark a payment successful - the CheckoutRequestID
    it's keyed on is visible to the customer's own browser, so the secret path segment is what
    actually stops anyone from faking Safaricom's confirmation."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Callback Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='callback-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA,
            amount=self.booking.deposit_amount, status=PaymentStatus.PENDING,
            mpesa_checkout_request_id='ws_CO_real_checkout_id',
        )

    @patch('payments.views.config')
    def test_wrong_secret_is_rejected_and_payment_is_untouched(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            '/api/payments/mpesa/callback/not-the-real-secret/',
            callback_body('ws_CO_real_checkout_id'), format='json',
        )
        self.assertEqual(response.status_code, 404)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentStatus.PENDING)

    @patch('payments.views.config')
    def test_missing_secret_configuration_rejects_everything(self, mock_config):
        # No MPESA_CALLBACK_SECRET set at all - refuse every callback rather than silently
        # accepting an unguarded one.
        mock_config.side_effect = lambda key, default='': default
        response = self.client.post(
            '/api/payments/mpesa/callback/anything/',
            callback_body('ws_CO_real_checkout_id'), format='json',
        )
        self.assertEqual(response.status_code, 404)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentStatus.PENDING)

    @patch('payments.views.config')
    def test_correct_secret_with_successful_result_confirms_payment_and_booking(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/callback/{REAL_SECRET}/',
            callback_body('ws_CO_real_checkout_id', result_code=0), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentStatus.SUCCESSFUL)
        self.assertEqual(self.payment.mpesa_receipt_number, 'NLJ7RT61SV')

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.CONFIRMED)

    @patch('payments.views.config')
    def test_correct_secret_with_failed_result_marks_payment_failed(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/callback/{REAL_SECRET}/',
            callback_body('ws_CO_real_checkout_id', result_code=1), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentStatus.FAILED)

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.PENDING)


class PaymentStatusPollingTests(APITestCase):
    """Lets the frontend poll whether an STK push actually went through, instead of leaving the
    customer staring at "check your phone" forever with no way to know if it failed."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Polling Driver', is_active=True)
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='polling-client@example.com', password='pass12345!')
        self.booking = make_booking(self.customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA,
            amount=self.booking.deposit_amount, status=PaymentStatus.PENDING,
        )

    def test_owner_can_poll_their_own_payment_status(self):
        self.client.force_authenticate(user=self.customer)
        response = self.client.get(f'/api/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'pending')

    def test_another_customer_cannot_poll_someone_elses_payment(self):
        other_customer = User.objects.create_user(username='other-polling@example.com', password='pass12345!')
        self.client.force_authenticate(user=other_customer)
        response = self.client.get(f'/api/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 404)

    def test_unauthenticated_user_cannot_poll_a_payment(self):
        response = self.client.get(f'/api/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 401)

    def test_staff_can_poll_any_payment(self):
        staff = User.objects.create_user(username='polling-staff@example.com', password='pass12345!', is_staff=True)
        self.client.force_authenticate(user=staff)
        response = self.client.get(f'/api/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 200)

    def test_token_payment_status_reflects_the_real_payment(self):
        self.payment.status = PaymentStatus.SUCCESSFUL
        self.payment.save(update_fields=['status'])
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'successful')

    def test_token_payment_status_rejects_a_payment_from_a_different_booking(self):
        other_customer = User.objects.create_user(username='other-token-client@example.com', password='pass12345!')
        other_booking = make_booking(other_customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING)
        response = self.client.get(f'/api/pay/{other_booking.customer_token}/payments/{self.payment.id}/')
        self.assertEqual(response.status_code, 404)

    def test_no_login_pay_page_rejects_an_expired_token(self):
        long_ago = timezone.localdate() - timedelta(days=60)
        self.booking.start_date = long_ago
        self.booking.end_date = long_ago
        self.booking.save(update_fields=['start_date', 'end_date'])
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        self.assertEqual(response.status_code, 404)

    def test_no_login_pay_page_works_within_the_grace_period(self):
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        self.assertEqual(response.status_code, 200)


class StkPushCooldownTests(APITestCase):
    """A retry (e.g. after the frontend gives up polling) shouldn't be able to fire a second
    concurrent STK push while the first one might still complete - that's how a customer ends
    up paying twice with nothing catching it."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Cooldown Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='cooldown-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_a_second_push_within_the_cooldown_is_rejected(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)

        with self.assertRaises(PaymentValidationError):
            initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)
        self.assertEqual(mock_stk.call_count, 1)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_a_push_is_allowed_again_once_the_pending_one_is_marked_failed(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        payment, _ = initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)
        payment.status = PaymentStatus.FAILED
        payment.save(update_fields=['status'])

        initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)
        self.assertEqual(mock_stk.call_count, 2)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_a_push_is_allowed_again_after_the_cooldown_window_passes(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        payment, _ = initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=5))

        initiate_stk_push_payment(self.booking, '254700000000', self.booking.deposit_amount)
        self.assertEqual(mock_stk.call_count, 2)

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.PENDING)


class DjangoAdminPayoutActionTests(APITestCase):
    """The Django admin's own bulk action used to bypass the cash-payout verification gate
    entirely - it called payout.mark_paid() directly with no check at all. Tests the
    ModelAdmin action directly (rather than via the /admin/ URL) since that URL is only
    registered when DEBUG is on, and Django's test runner always forces DEBUG off."""

    def setUp(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from .admin import DriverPayoutAdmin

        self.superadmin = User.objects.create_superuser(username='django-admin-super@example.com', password='pass12345!')
        driver = Driver.objects.create(full_name='Django Admin Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='django-admin-client@example.com', password='pass12345!')
        booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)
        Payment.objects.create(
            booking=booking, method=PaymentMethod.CASH, amount=booking.total_amount, status=PaymentStatus.SUCCESSFUL,
        )
        booking.confirm_if_deposit_met()
        self.payout = DriverPayout.objects.get(booking=booking)
        assert self.payout.needs_verification and not self.payout.is_verified

        self.admin = DriverPayoutAdmin(DriverPayout, AdminSite())
        request = RequestFactory().post('/admin/payments/driverpayout/')
        request.user = self.superadmin
        request.session = {}
        request._messages = FallbackStorage(request)
        self.request = request

    def test_bulk_action_does_not_pay_out_an_unverified_cash_sourced_payout(self):
        self.admin.mark_as_paid(self.request, DriverPayout.objects.filter(pk=self.payout.pk))
        self.payout.refresh_from_db()
        self.assertFalse(self.payout.is_paid)

    def test_bulk_action_still_pays_out_a_verified_payout(self):
        self.payout.verify('Confirmed with customer.')
        self.admin.mark_as_paid(self.request, DriverPayout.objects.filter(pk=self.payout.pk))
        self.payout.refresh_from_db()
        self.assertTrue(self.payout.is_paid)


class DisputeCashPaymentTests(APITestCase):
    """The one independent check a customer has on a driver's self-reported cash payment -
    reached via the no-login link in their cash_payment_recorded email, same customer_token
    mechanism as the payment page itself."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Dispute Driver', is_active=True)
        vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='dispute-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.cash_payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CASH, amount=self.booking.total_amount,
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
        )
        self.booking.confirm_if_deposit_met()
        self.payout = DriverPayout.objects.get(booking=self.booking)

    def _url(self, payment=None):
        payment = payment or self.cash_payment
        return f'/api/pay/{self.booking.customer_token}/payments/{payment.id}/dispute/'

    def test_can_view_the_payment_before_disputing(self):
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['is_disputed'])

    def test_filing_a_dispute_flags_the_payment(self):
        response = self.client.post(self._url(), {'note': 'I never paid this.'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.cash_payment.refresh_from_db()
        self.assertTrue(self.cash_payment.is_disputed)
        self.assertIsNotNone(self.cash_payment.disputed_at)
        self.assertEqual(self.cash_payment.dispute_note, 'I never paid this.')

    def test_filing_a_dispute_notifies_staff(self):
        # Email is this app's only notification channel - without this, a dispute that re-locks
        # an already-verified (or even already-paid) payout could sit unnoticed indefinitely.
        staff = User.objects.create_user(
            username='dispute-staff@example.com', email='dispute-staff@example.com',
            password='pass12345!', is_staff=True,
        )
        mail.outbox = []
        self.client.post(self._url(), {'note': 'I never paid this.'}, format='json')
        disputed_emails = [m for m in mail.outbox if 'Payment disputed' in m.subject]
        self.assertEqual(len(disputed_emails), 1)
        self.assertIn(staff.email, disputed_emails[0].bcc)

    def test_filing_a_dispute_notifies_admins_in_app(self):
        from notifications.models import Notification, NotificationEvent

        self.client.post(self._url(), {'note': 'I never paid this.'}, format='json')
        notification = Notification.objects.get(event=NotificationEvent.PAYMENT_DISPUTED)
        self.assertIn(str(self.booking.id), notification.message)

    def test_filing_a_dispute_relocks_an_already_verified_payout(self):
        self.payout.verify('Confirmed with customer (turned out to be wrong).')
        self.assertTrue(self.payout.is_verified)

        self.client.post(self._url(), {'note': 'Actually never paid.'}, format='json')

        self.payout.refresh_from_db()
        self.assertTrue(self.payout.needs_verification)
        self.assertFalse(self.payout.is_verified)

    def test_cannot_dispute_a_payout_already_paid_out(self):
        self.payout.verify('Confirmed.')
        self.payout.mark_paid()
        self.client.post(self._url(), {'note': 'Too late, disputing anyway.'}, format='json')
        self.payout.refresh_from_db()
        self.assertTrue(self.payout.is_paid)
        self.assertTrue(self.payout.is_verified)  # left untouched - already disbursed

    def test_only_cash_payments_can_be_disputed(self):
        mpesa_payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('100'),
            status=PaymentStatus.SUCCESSFUL,
        )
        response = self.client.post(self._url(mpesa_payment), {'note': 'Not mine.'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_wrong_token_is_a_404(self):
        response = self.client.get(f'/api/pay/{uuid.uuid4()}/payments/{self.cash_payment.id}/dispute/')
        self.assertEqual(response.status_code, 404)

    def test_payment_belonging_to_a_different_booking_is_a_404(self):
        other_customer = User.objects.create_user(username='other-dispute@example.com', password='pass12345!')
        other_vehicle = make_vehicle(name='Other Car', price_per_day=Decimal('1000'))
        other_booking = make_booking(other_customer, other_vehicle, status=BookingStatus.PENDING)
        response = self.client.get(f'/api/pay/{other_booking.customer_token}/payments/{self.cash_payment.id}/dispute/')
        self.assertEqual(response.status_code, 404)


class ResolveDisputeTests(APITestCase):
    """Staff clearing a customer's dispute once it's been investigated - the one action that
    was previously entirely missing (is_disputed could only ever be set True, never cleared).
    Requires a note, the same attested-action pattern as AdminDriverPayoutViewSet.verify."""

    def setUp(self):
        self.staff = User.objects.create_user(username='resolve-staff@example.com', password='pass12345!', is_staff=True)
        self.plain_user = User.objects.create_user(username='resolve-plain@example.com', password='pass12345!')
        self.driver = Driver.objects.create(full_name='Resolve Driver', is_active=True)
        vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='resolve-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CASH, amount=self.booking.total_amount,
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
            is_disputed=True, disputed_at=timezone.now(), dispute_note='I never paid this.',
        )
        self.booking.confirm_if_deposit_met()
        self.payout = DriverPayout.objects.get(booking=self.booking)

    def _url(self):
        return f'/api/payments/{self.payment.id}/resolve-dispute/'

    def test_staff_can_resolve_a_dispute_with_a_note(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url(), {'note': 'Confirmed with customer - payment was received.'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertFalse(self.payment.is_disputed)
        self.assertEqual(self.payment.dispute_resolution_note, 'Confirmed with customer - payment was received.')
        self.assertIsNotNone(self.payment.dispute_resolved_at)
        # The original complaint stays on record, separate from the resolution.
        self.assertEqual(self.payment.dispute_note, 'I never paid this.')

    def test_requires_a_note(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url(), {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.payment.refresh_from_db()
        self.assertTrue(self.payment.is_disputed)

    def test_cannot_resolve_a_payment_that_is_not_disputed(self):
        self.payment.is_disputed = False
        self.payment.save(update_fields=['is_disputed'])
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url(), {'note': 'Nothing to resolve.'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_does_not_touch_the_payouts_verification_state(self):
        self.payout.verify('Confirmed before the dispute was filed.')
        self.payout.needs_verification = True
        self.payout.is_verified = False
        self.payout.save(update_fields=['needs_verification', 'is_verified'])

        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url(), {'note': 'Resolved.'}, format='json')

        self.payout.refresh_from_db()
        self.assertFalse(self.payout.is_verified)  # left untouched - a separate attestation

    def test_non_staff_cannot_resolve_a_dispute(self):
        self.client.force_authenticate(user=self.plain_user)
        response = self.client.post(self._url(), {'note': 'Trying anyway.'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.payment.refresh_from_db()
        self.assertTrue(self.payment.is_disputed)

    def test_resolving_logs_an_audit_entry(self):
        from core.models import AuditLog

        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url(), {'note': 'Resolved after investigation.'}, format='json')
        entry = AuditLog.objects.get(action='payment.resolve_dispute')
        self.assertEqual(entry.detail, 'Resolved after investigation.')

    def test_resolving_notifies_admins_in_app(self):
        from notifications.models import Notification, NotificationEvent

        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url(), {'note': 'Resolved.'}, format='json')
        notification = Notification.objects.get(event=NotificationEvent.DISPUTE_RESOLVED)
        self.assertIn(str(self.booking.id), notification.message)


class ClientDeclareCashPaymentTests(APITestCase):
    """The client themselves declaring they're paying in cash, from the same no-login page used
    for M-Pesa - the self-service equivalent of a driver typing the amount on the client's
    behalf. Only records what the client says they're paying; the driver still has to separately
    confirm it was actually received before it counts toward the balance."""

    def setUp(self):
        self.driver = Driver.objects.create(user=User.objects.create_user(
            username='declare-driver@example.com', password='pass12345!',
        ), full_name='Declare Driver', is_active=True, cash_payments_enabled=True)
        vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='declare-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=self.driver, status=BookingStatus.PENDING)

    def _url(self, booking=None):
        return f'/api/pay/{(booking or self.booking).customer_token}/declare-cash/'

    def test_client_can_declare_a_cash_payment(self):
        response = self.client.post(self._url(), {'amount': str(self.booking.deposit_amount)}, format='json')
        self.assertEqual(response.status_code, 201)

        payment = Payment.objects.get(booking=self.booking)
        self.assertEqual(payment.method, PaymentMethod.CASH)
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertEqual(payment.recorded_by_driver_id, self.driver.id)
        self.assertEqual(Decimal(str(payment.amount)), self.booking.deposit_amount)

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.PENDING)  # not confirmed until the driver confirms

    def test_declared_payment_appears_as_pending_on_the_pay_page(self):
        self.client.post(self._url(), {'amount': str(self.booking.deposit_amount)}, format='json')
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        pending = response.json()['pending_payments']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['method'], 'cash')

    def test_driver_can_then_confirm_the_clients_declared_payment(self):
        self.client.post(self._url(), {'amount': str(self.booking.total_amount)}, format='json')
        payment = Payment.objects.get(booking=self.booking)

        driver_client = APIClient()
        driver_client.force_authenticate(user=self.driver.user)
        response = driver_client.post(f'/api/driver/payments/{payment.id}/confirm/')
        self.assertEqual(response.status_code, 200)

        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.SUCCESSFUL)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.CONFIRMED)

    def test_cannot_declare_cash_on_a_booking_with_no_driver(self):
        other_customer = User.objects.create_user(username='no-driver-client@example.com', password='pass12345!')
        other_vehicle = make_vehicle(name='No Driver Car', price_per_day=Decimal('1000'))
        other_booking = make_booking(other_customer, other_vehicle, status=BookingStatus.PENDING)
        response = self.client.post(self._url(other_booking), {'amount': '100'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=other_booking).exists())

    def test_cannot_declare_an_amount_exceeding_the_balance_due(self):
        response = self.client.post(
            self._url(), {'amount': str(self.booking.total_amount + 1)}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_cannot_declare_a_zero_or_negative_amount(self):
        for bad_amount in ('0', '-500'):
            response = self.client.post(self._url(), {'amount': bad_amount}, format='json')
            self.assertEqual(response.status_code, 400, f'amount={bad_amount} should have been rejected')
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_non_numeric_amount_is_rejected(self):
        response = self.client.post(self._url(), {'amount': 'abc'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_cannot_declare_cash_when_disabled_for_the_assigned_driver(self):
        self.driver.cash_payments_enabled = False
        self.driver.save(update_fields=['cash_payments_enabled'])

        response = self.client.post(self._url(), {'amount': str(self.booking.deposit_amount)}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_pay_page_reflects_whether_the_driver_accepts_cash(self):
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        self.assertTrue(response.json()['driver_cash_enabled'])

        self.driver.cash_payments_enabled = False
        self.driver.save(update_fields=['cash_payments_enabled'])
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        self.assertFalse(response.json()['driver_cash_enabled'])

    def test_wrong_token_is_a_404(self):
        response = self.client.post(
            f'/api/pay/{uuid.uuid4()}/declare-cash/', {'amount': '100'}, format='json',
        )
        self.assertEqual(response.status_code, 404)

    def test_expired_token_is_a_404(self):
        long_ago = timezone.localdate() - timedelta(days=60)
        self.booking.start_date = long_ago
        self.booking.end_date = long_ago
        self.booking.save(update_fields=['start_date', 'end_date'])
        response = self.client.post(self._url(), {'amount': '100'}, format='json')
        self.assertEqual(response.status_code, 404)


class PaymentReminderTests(APITestCase):
    """Staff can nudge a driver who's sitting on a pending (declared but unconfirmed) payment -
    the only prompt otherwise is the driver noticing it in their own portal."""

    def setUp(self):
        self.staff = User.objects.create_user(username='remind-staff@example.com', password='pass12345!', is_staff=True)
        self.superadmin = User.objects.create_superuser(username='remind-super@example.com', password='pass12345!')
        self.plain_user = User.objects.create_user(username='remind-plain@example.com', password='pass12345!')
        self.driver = Driver.objects.create(
            user=User.objects.create_user(username='remind-driver@example.com', password='pass12345!'),
            full_name='Remind Driver', is_active=True, email='remind-driver@example.com',
        )
        vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='remind-customer@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CASH, amount=Decimal('500'),
            status=PaymentStatus.PENDING, recorded_by_driver=self.driver,
        )

    def test_staff_can_remind_driver_of_a_pending_payment(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertIsNotNone(self.payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('remind-driver@example.com', mail.outbox[0].to)

    def test_reminding_notifies_the_driver_in_app(self):
        from notifications.models import Notification, NotificationEvent

        self.client.force_authenticate(user=self.staff)
        self.client.post(f'/api/payments/{self.payment.id}/remind/')
        notification = Notification.objects.get(event=NotificationEvent.PAYMENT_REMINDER)
        self.assertEqual(notification.driver_id, self.driver.id)

    def test_cannot_remind_about_an_already_confirmed_payment(self):
        self.payment.status = PaymentStatus.SUCCESSFUL
        self.payment.save(update_fields=['status'])
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_cooldown_blocks_an_immediate_second_reminder(self):
        self.client.force_authenticate(user=self.staff)
        first = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(first.status_code, 200)
        second = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(second.status_code, 400)
        self.assertEqual(len(mail.outbox), 1)

    def test_reminder_allowed_again_once_cooldown_has_passed(self):
        self.payment.last_reminded_at = timezone.now() - timedelta(hours=2)
        self.payment.save(update_fields=['last_reminded_at'])
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_superadmin_can_also_remind_driver(self):
        self.client.force_authenticate(user=self.superadmin)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_non_staff_cannot_remind(self):
        self.client.force_authenticate(user=self.plain_user)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 403)

    def test_cannot_remind_a_payment_with_no_driver(self):
        self.payment.recorded_by_driver = None
        self.payment.save(update_fields=['recorded_by_driver'])
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{self.payment.id}/remind/')
        self.assertEqual(response.status_code, 400)


class CashDepositReminderTests(APITestCase):
    """Staff can nudge a driver who's confirmed collecting cash but hasn't yet redeposited it
    into the company Paybill - distinct from PaymentReminderTests, which is about confirming
    receipt in the first place."""

    def setUp(self):
        self.staff = User.objects.create_user(username='depremind-staff@example.com', password='pass12345!', is_staff=True)
        self.plain_user = User.objects.create_user(username='depremind-plain@example.com', password='pass12345!')
        self.driver = Driver.objects.create(
            user=User.objects.create_user(username='depremind-driver@example.com', password='pass12345!'),
            full_name='DepRemind Driver', is_active=True, email='depremind-driver@example.com',
        )
        vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='depremind-customer@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CASH, amount=Decimal('500'),
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
        )

    def _url(self):
        return f'/api/payments/{self.payment.id}/remind-deposit/'

    def test_staff_can_remind_driver_to_deposit_cash(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url())
        self.assertEqual(response.status_code, 200)
        self.payment.refresh_from_db()
        self.assertIsNotNone(self.payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('depremind-driver@example.com', mail.outbox[0].to)

    def test_reminding_notifies_the_driver_in_app(self):
        from notifications.models import Notification, NotificationEvent

        self.client.force_authenticate(user=self.staff)
        self.client.post(self._url())
        notification = Notification.objects.get(event=NotificationEvent.CASH_DEPOSIT_REMINDER)
        self.assertEqual(notification.driver_id, self.driver.id)

    def test_cannot_remind_once_already_deposited(self):
        CashDeposit.objects.create(
            payment=self.payment, amount=self.payment.amount, mpesa_reference='QWE1234567', logged_by=self.driver,
        )
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_cannot_remind_about_a_pending_cash_payment(self):
        self.payment.status = PaymentStatus.PENDING
        self.payment.save(update_fields=['status'])
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(self._url())
        self.assertEqual(response.status_code, 400)

    def test_cannot_remind_about_a_card_payment(self):
        card_payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CARD, amount=Decimal('500'),
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
        )
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{card_payment.id}/remind-deposit/')
        self.assertEqual(response.status_code, 400)

    def test_cooldown_blocks_an_immediate_second_reminder(self):
        self.client.force_authenticate(user=self.staff)
        first = self.client.post(self._url())
        self.assertEqual(first.status_code, 200)
        second = self.client.post(self._url())
        self.assertEqual(second.status_code, 400)
        self.assertEqual(len(mail.outbox), 1)

    def test_non_staff_cannot_remind(self):
        self.client.force_authenticate(user=self.plain_user)
        response = self.client.post(self._url())
        self.assertEqual(response.status_code, 403)


class StkPushOrgScopingTests(APITestCase):
    """Every other admin-facing endpoint resolves its booking through an org-scoped
    get_queryset(), so an org-admin never even sees another organization's data. stk_push is the
    exception - it resolves the booking straight from the request body - so it needs its own
    explicit org check to avoid letting a FleetPartner's own staff trigger a real M-Pesa charge
    attempt against a booking that isn't theirs."""

    def setUp(self):
        self.platform_staff = User.objects.create_user(username='stk-platform-staff@example.com', password='pass12345!', is_staff=True)

        self.org_a = FleetPartner.objects.create(name='STK Org A', platform_fee_percent=Decimal('10'))
        self.org_a_staff = User.objects.create_user(username='stk-org-a-staff@example.com', password='pass12345!', is_staff=True)
        StaffOrganization.objects.create(user=self.org_a_staff, organization=self.org_a)
        self.org_a_vehicle = make_vehicle(name='STK Org A Car', owner=self.org_a, is_company_owned=True, price_per_day=Decimal('1000'))

        self.org_b = FleetPartner.objects.create(name='STK Org B', platform_fee_percent=Decimal('10'))
        self.org_b_vehicle = make_vehicle(name='STK Org B Car', owner=self.org_b, is_company_owned=True, price_per_day=Decimal('1000'))

        self.customer = User.objects.create_user(username='stk-org-customer@example.com', password='pass12345!')
        self.other_customer = User.objects.create_user(username='stk-other-customer@example.com', password='pass12345!')
        self.org_a_booking = make_booking(self.customer, self.org_a_vehicle, status=BookingStatus.PENDING)
        self.org_b_booking = make_booking(self.other_customer, self.org_b_vehicle, status=BookingStatus.PENDING)

    def _post(self, booking):
        return self.client.post('/api/payments/mpesa/stk-push/', {
            'booking': booking.id, 'phone_number': '254700000000', 'amount': str(booking.deposit_amount),
        }, format='json')

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_org_admin_can_stk_push_their_own_orgs_booking(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        self.client.force_authenticate(user=self.org_a_staff)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 202)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_org_admin_cannot_stk_push_another_orgs_booking(self, mock_stk):
        self.client.force_authenticate(user=self.org_a_staff)
        response = self._post(self.org_b_booking)
        self.assertEqual(response.status_code, 403)
        mock_stk.assert_not_called()

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_platform_staff_can_stk_push_any_booking(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        self.client.force_authenticate(user=self.platform_staff)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 202)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_customer_can_stk_push_their_own_booking(self, mock_stk):
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        self.client.force_authenticate(user=self.customer)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 202)

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_customer_cannot_stk_push_someone_elses_booking(self, mock_stk):
        self.client.force_authenticate(user=self.customer)
        response = self._post(self.org_b_booking)
        self.assertEqual(response.status_code, 403)
        mock_stk.assert_not_called()


class DeclareBankTransferOrgScopingTests(APITestCase):
    """The authenticated equivalent of StkPushOrgScopingTests above, for the main booking flow's
    own bank transfer declaration (frontend/src/views/BookingView.vue) rather than the no-login
    pay-by-link page's token_declare_bank_transfer_payment. Same org-scoping concern: this also
    resolves its booking straight from the request body, so it needs the same explicit check."""

    def setUp(self):
        self.platform_staff = User.objects.create_user(username='bt-platform-staff@example.com', password='pass12345!', is_staff=True)

        self.org_a = FleetPartner.objects.create(name='BT Org A', platform_fee_percent=Decimal('10'))
        self.org_a_staff = User.objects.create_user(username='bt-org-a-staff@example.com', password='pass12345!', is_staff=True)
        StaffOrganization.objects.create(user=self.org_a_staff, organization=self.org_a)
        self.org_a_vehicle = make_vehicle(name='BT Org A Car', owner=self.org_a, is_company_owned=True, price_per_day=Decimal('1000'))

        self.org_b = FleetPartner.objects.create(name='BT Org B', platform_fee_percent=Decimal('10'))
        self.org_b_vehicle = make_vehicle(name='BT Org B Car', owner=self.org_b, is_company_owned=True, price_per_day=Decimal('1000'))

        self.customer = User.objects.create_user(username='bt-org-customer@example.com', password='pass12345!')
        self.other_customer = User.objects.create_user(username='bt-other-customer@example.com', password='pass12345!')
        self.org_a_booking = make_booking(self.customer, self.org_a_vehicle, status=BookingStatus.PENDING)
        self.org_b_booking = make_booking(self.other_customer, self.org_b_vehicle, status=BookingStatus.PENDING)

    def _post(self, booking):
        return self.client.post('/api/payments/bank-transfer/declare/', {
            'booking': booking.id, 'amount': str(booking.deposit_amount), 'reference': 'QGH7XXXXXX',
        }, format='json')

    def test_org_admin_can_declare_a_bank_transfer_on_their_own_orgs_booking(self):
        self.client.force_authenticate(user=self.org_a_staff)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 201)

    def test_org_admin_cannot_declare_a_bank_transfer_on_another_orgs_booking(self):
        self.client.force_authenticate(user=self.org_a_staff)
        response = self._post(self.org_b_booking)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Payment.objects.filter(booking=self.org_b_booking).exists())

    def test_platform_staff_can_declare_a_bank_transfer_on_any_booking(self):
        self.client.force_authenticate(user=self.platform_staff)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 201)

    def test_customer_can_declare_a_bank_transfer_on_their_own_booking(self):
        self.client.force_authenticate(user=self.customer)
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get(booking=self.org_a_booking)
        self.assertEqual(payment.method, PaymentMethod.BANK_TRANSFER)
        self.assertEqual(payment.status, PaymentStatus.PENDING)

    def test_customer_cannot_declare_a_bank_transfer_on_someone_elses_booking(self):
        self.client.force_authenticate(user=self.customer)
        response = self._post(self.org_b_booking)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Payment.objects.filter(booking=self.org_b_booking).exists())

    def test_unauthenticated_user_cannot_declare_a_bank_transfer(self):
        response = self._post(self.org_a_booking)
        self.assertEqual(response.status_code, 401)

    def test_declared_bank_transfer_appears_in_the_bookings_own_pending_payments(self):
        self.client.force_authenticate(user=self.customer)
        self._post(self.org_a_booking)
        response = self.client.get(f'/api/bookings/{self.org_a_booking.id}/')
        pending = response.json()['pending_payments']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['method'], 'bank_transfer')


class OverpaymentGuardTests(APITestCase):
    """Each payment path checks its amount against the balance due at the moment it's created or
    declared, but that alone isn't enough: two payments that each individually fit the remaining
    balance can still combine to overpay the booking if both later succeed. These check that the
    still-unresolved (PENDING) amount from one path is reserved against what another path is
    allowed to ask for, and that confirming a stale declared payment re-checks the balance as it
    stands now rather than as it stood at declaration time."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Overpay Driver', is_active=True, cash_payments_enabled=True)
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))  # KES 7000 total (7 days)
        self.customer = User.objects.create_user(username='overpay-client@example.com', password='pass12345!')
        self.booking = make_booking(self.customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING)
        assert self.booking.total_amount == Decimal('7000.00')

    @patch('payments.services.mpesa.initiate_stk_push')
    def test_declared_cash_payment_reserves_balance_against_a_later_stk_push(self, mock_stk):
        # Driver declares cash for the full balance - still PENDING, not yet real money.
        declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)

        # A customer-initiated M-Pesa push for the same balance should now be rejected: if both
        # later succeeded, the booking would be paid for twice over.
        mock_stk.return_value = {'CheckoutRequestID': 'ws_CO_1'}
        with self.assertRaises(PaymentValidationError):
            initiate_stk_push_payment(self.booking, '254700000000', self.booking.total_amount)
        mock_stk.assert_not_called()

    def test_two_declared_cash_payments_cannot_together_exceed_the_balance(self):
        declare_offline_payment(self.booking, PaymentMethod.CASH, Decimal('4000'), driver=self.driver)
        with self.assertRaises(PaymentValidationError):
            declare_offline_payment(self.booking, PaymentMethod.CASH, Decimal('4000'), driver=self.driver)

    def test_a_second_payment_is_still_allowed_once_it_fits_what_remains(self):
        declare_offline_payment(self.booking, PaymentMethod.CASH, Decimal('4000'), driver=self.driver)
        # Only KES 3000 of the KES 7000 total is still unreserved.
        declare_offline_payment(self.booking, PaymentMethod.CASH, Decimal('3000'), driver=self.driver)
        self.assertEqual(Payment.objects.filter(booking=self.booking).count(), 2)

    def test_confirming_a_stale_declared_payment_is_rejected_if_already_covered_elsewhere(self):
        cash_payment = declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)

        # The customer pays the whole balance via M-Pesa while the cash declaration just sits
        # there unconfirmed (simulating the real STK callback landing independently).
        Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA,
            amount=self.booking.total_amount, status=PaymentStatus.SUCCESSFUL,
        )

        with self.assertRaises(PaymentValidationError):
            confirm_offline_payment(cash_payment)

        cash_payment.refresh_from_db()
        self.assertEqual(cash_payment.status, PaymentStatus.PENDING)  # left untouched, not silently confirmed

    def test_confirming_the_only_pending_payment_still_works_normally(self):
        cash_payment = declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)
        confirm_offline_payment(cash_payment)
        cash_payment.refresh_from_db()
        self.assertEqual(cash_payment.status, PaymentStatus.SUCCESSFUL)


class StaleMpesaPaymentTests(APITestCase):
    """A dead STK Push (the customer let it time out, or never approved it) never resolves on
    its own - there's no Safaricom Transaction Status Query integration to ask, so nothing ever
    marks it FAILED automatically. Without treating one as abandoned once it's clearly too old to
    still be in flight, it would permanently reserve its amount against the booking's balance
    (see OverpaymentGuardTests) and block the customer from paying any other way."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Stale Driver', is_active=True, cash_payments_enabled=True)
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))  # KES 7000 total
        self.customer = User.objects.create_user(username='stale-client@example.com', password='pass12345!')
        self.booking = make_booking(self.customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING)

    def _make_stale_mpesa_pending(self, amount):
        payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=amount, status=PaymentStatus.PENDING,
        )
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=10))
        return payment

    def test_a_stale_pending_mpesa_payment_does_not_block_a_new_declare(self):
        self._make_stale_mpesa_pending(self.booking.total_amount)
        # Should succeed - the stale PENDING mpesa payment is treated as abandoned, not reserved.
        declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)
        self.assertEqual(Payment.objects.filter(booking=self.booking, status=PaymentStatus.PENDING).count(), 2)

    def test_a_fresh_pending_mpesa_payment_still_blocks(self):
        Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA,
            amount=self.booking.total_amount, status=PaymentStatus.PENDING,
        )
        with self.assertRaises(PaymentValidationError):
            declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)

    def test_a_stale_pending_cash_payment_still_blocks(self):
        # Cash/card intentionally stay reserved no matter how old - a driver can legitimately
        # take a while to confirm one (see PaymentViewSet.remind), unlike a dead STK push.
        payment = declare_offline_payment(self.booking, PaymentMethod.CASH, self.booking.total_amount, driver=self.driver)
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=6))
        with self.assertRaises(PaymentValidationError):
            declare_offline_payment(self.booking, PaymentMethod.CARD, self.booking.total_amount, driver=self.driver)


class ExpireStaleMpesaPaymentsCommandTests(APITestCase):
    """The management command that actually flips a stale PENDING M-Pesa payment to FAILED,
    since nothing else ever will without a Safaricom Transaction Status Query integration - now
    run automatically by payments.scheduler's background sweep (see SchedulerTests), but this
    command remains available for an immediate one-off run."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Command Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='command-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)

        self.stale_mpesa = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('1000'), status=PaymentStatus.PENDING,
        )
        Payment.objects.filter(pk=self.stale_mpesa.pk).update(created_at=timezone.now() - timedelta(minutes=10))

        self.fresh_mpesa = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('1000'), status=PaymentStatus.PENDING,
        )
        self.stale_cash = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.CASH, amount=Decimal('1000'),
            status=PaymentStatus.PENDING, recorded_by_driver=driver,
        )
        Payment.objects.filter(pk=self.stale_cash.pk).update(created_at=timezone.now() - timedelta(minutes=10))

    def test_marks_only_stale_pending_mpesa_payments_as_failed(self):
        from io import StringIO

        from django.core.management import call_command

        call_command('expire_stale_mpesa_payments', stdout=StringIO())

        self.stale_mpesa.refresh_from_db()
        self.fresh_mpesa.refresh_from_db()
        self.stale_cash.refresh_from_db()
        self.assertEqual(self.stale_mpesa.status, PaymentStatus.FAILED)
        self.assertEqual(self.fresh_mpesa.status, PaymentStatus.PENDING)
        self.assertEqual(self.stale_cash.status, PaymentStatus.PENDING)

    def test_shared_service_function_does_the_same_thing(self):
        # payments.scheduler's background sweep calls this directly, bypassing the management
        # command wrapper entirely - confirm it alone has the exact same effect.
        from payments.services import expire_stale_mpesa_payments

        count = expire_stale_mpesa_payments()
        self.assertEqual(count, 1)

        self.stale_mpesa.refresh_from_db()
        self.fresh_mpesa.refresh_from_db()
        self.assertEqual(self.stale_mpesa.status, PaymentStatus.FAILED)
        self.assertEqual(self.fresh_mpesa.status, PaymentStatus.PENDING)


class SchedulerTests(TestCase):
    """payments.scheduler.start() runs a background sweep automatically instead of requiring an
    external cron/Task Scheduler entry - these only cover the guard logic (_should_run), never
    the actual thread/sleep loop, since that's not something a fast unit test should wait on."""

    def _should_run_with_argv(self, argv, run_main=None):
        import os

        from payments import scheduler

        old_argv, old_run_main = sys.argv, os.environ.get('RUN_MAIN')
        sys.argv = argv
        if run_main is None:
            os.environ.pop('RUN_MAIN', None)
        else:
            os.environ['RUN_MAIN'] = run_main
        try:
            return scheduler._should_run()
        finally:
            sys.argv = old_argv
            if old_run_main is None:
                os.environ.pop('RUN_MAIN', None)
            else:
                os.environ['RUN_MAIN'] = old_run_main

    def test_does_not_run_under_test(self):
        self.assertFalse(self._should_run_with_argv(['manage.py', 'test']))

    def test_does_not_run_under_migrate_or_shell(self):
        self.assertFalse(self._should_run_with_argv(['manage.py', 'migrate']))
        self.assertFalse(self._should_run_with_argv(['manage.py', 'shell']))

    def test_does_not_run_under_runserver_before_the_autoreload_worker_forks(self):
        self.assertFalse(self._should_run_with_argv(['manage.py', 'runserver']))

    def test_runs_under_runserver_once_run_main_is_set(self):
        self.assertTrue(self._should_run_with_argv(['manage.py', 'runserver'], run_main='true'))

    def test_runs_for_a_production_wsgi_entrypoint(self):
        # gunicorn/uwsgi don't go through manage.py at all, so argv won't match any known
        # subcommand - this should default to "yes, start it".
        self.assertTrue(self._should_run_with_argv(['/usr/bin/gunicorn', 'silverlake.wsgi']))

    def test_start_is_idempotent(self):
        from payments import scheduler

        original_started = scheduler._started
        try:
            scheduler._started = True  # simulate an already-started sweep
            scheduler.start()  # must not raise or start a second thread
        finally:
            scheduler._started = original_started


class RecordSweepFailureTests(APITestCase):
    """_record_sweep_failure() is what makes a background sweep's exception visible anywhere
    beyond `docker logs` (see core.models.ClientErrorReport, System Health's "Recent Errors"
    table) - _sweep_loop's own infinite sleep loop is deliberately not exercised here, same as
    SchedulerTests above, but the failure-recording it calls into is a plain function worth
    testing directly."""

    def test_persists_a_scheduler_sourced_report_with_a_real_traceback(self):
        from payments.scheduler import _record_sweep_failure

        try:
            raise ValueError('boom')
        except ValueError:
            _record_sweep_failure('Some sweep failed')

        report = ClientErrorReport.objects.get(message='Some sweep failed')
        self.assertEqual(report.source, ClientErrorReport.Source.SCHEDULER)
        self.assertIsNone(report.user_id)
        self.assertIn('ValueError: boom', report.stack)


class EscalateStuckBookingsTests(APITestCase):
    """The automated counterpart to the manual Remind Driver/Remind Deposit/Remind Balance
    buttons - a booking past its scheduled end date with an unresolved payment/deposit issue
    gets auto-reminded (and, after long enough, staff get pulled in directly), without anyone
    having to notice and click a button."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Escalation Driver', is_active=True, email='escalation-driver@example.com')
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='escalation-client@example.com', password='pass12345!')
        self.overdue_booking = make_booking(
            self.customer, self.vehicle, driver=self.driver, status=BookingStatus.CONFIRMED,
            start_date=timezone.localdate() - timedelta(days=5), end_date=timezone.localdate() - timedelta(days=1),
        )

    def _run(self):
        from payments.services import escalate_stuck_bookings

        escalate_stuck_bookings()

    def test_a_stale_pending_payment_gets_an_automatic_reminder(self):
        payment = Payment.objects.create(
            booking=self.overdue_booking, method=PaymentMethod.CASH, amount=Decimal('1000'),
            status=PaymentStatus.PENDING, recorded_by_driver=self.driver,
        )
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)
        self.assertTrue(any('confirm a' in m.subject.lower() for m in mail.outbox))

    def test_undeposited_cash_contributes_to_staff_escalation_but_isnt_reminded_here(self):
        # Reminding the driver is remind_undeposited_cash's job now (see that function's own
        # tests) - this only still needs to notice undeposited cash exists, to fold it into
        # staff escalation once the booking itself is stuck.
        User.objects.create_user(username='cash-escalation-staff@example.com', email='cash-escalation-staff@example.com', password='pass12345!', is_staff=True)
        self.overdue_booking.start_date = timezone.localdate() - timedelta(days=10)
        self.overdue_booking.end_date = timezone.localdate() - timedelta(days=4)
        self.overdue_booking.save(update_fields=['start_date', 'end_date'])
        Payment.objects.create(
            booking=self.overdue_booking, method=PaymentMethod.CASH, amount=Decimal('1000'),
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
        )
        mail.outbox = []
        self._run()
        self.overdue_booking.refresh_from_db()
        self.assertIsNotNone(self.overdue_booking.payment_escalated_at)
        staff_emails = [m for m in mail.outbox if 'needs attention' in m.subject.lower()]
        self.assertEqual(len(staff_emails), 1)
        self.assertIn('not been deposited', staff_emails[0].body)

    def test_an_outstanding_balance_with_nothing_declared_gets_a_balance_reminder(self):
        mail.outbox = []
        self._run()
        self.overdue_booking.refresh_from_db()
        self.assertIsNotNone(self.overdue_booking.last_balance_reminder_at)
        self.assertTrue(any('outstanding balance' in m.subject.lower() for m in mail.outbox))

    def test_reminder_cooldown_prevents_an_immediate_second_auto_reminder(self):
        self.overdue_booking.last_balance_reminder_at = timezone.now()
        self.overdue_booking.save(update_fields=['last_balance_reminder_at'])
        mail.outbox = []
        self._run()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_booking_not_yet_overdue_is_left_alone(self):
        booking = make_booking(
            self.customer, self.vehicle, driver=self.driver, status=BookingStatus.CONFIRMED,
        )
        mail.outbox = []
        self._run()
        booking.refresh_from_db()
        self.assertIsNone(booking.last_balance_reminder_at)

    def test_a_booking_with_no_driver_is_left_alone(self):
        from bookings.models import ServiceType

        # WITH_DRIVER (make_booking's default) auto-fills the vehicle's own driver on save() if
        # none is given (see Booking._apply_default_driver) - SELF_DRIVE is the only way to get a
        # genuinely driver-less booking on a vehicle that has one assigned.
        self_drive_booking = make_booking(
            self.customer, self.vehicle, status=BookingStatus.CONFIRMED, service_type=ServiceType.SELF_DRIVE,
            start_date=timezone.localdate() - timedelta(days=5), end_date=timezone.localdate() - timedelta(days=1),
        )
        mail.outbox = []
        self._run()
        self_drive_booking.refresh_from_db()
        self.assertIsNone(self_drive_booking.last_balance_reminder_at)

    def test_a_fully_paid_booking_needing_only_a_trip_confirmation_is_not_touched(self):
        # Fully paid, nobody clicked End Trip - this is a trip-lifecycle nudge, not a payment
        # one, so the escalation sweep (specifically about money) should do nothing here.
        Payment.objects.create(
            booking=self.overdue_booking, method=PaymentMethod.MPESA,
            amount=self.overdue_booking.total_amount, status=PaymentStatus.SUCCESSFUL,
        )
        mail.outbox = []
        self._run()
        self.overdue_booking.refresh_from_db()
        self.assertIsNone(self.overdue_booking.last_balance_reminder_at)
        self.assertIsNone(self.overdue_booking.payment_escalated_at)

    def test_does_not_escalate_to_staff_before_the_threshold(self):
        User.objects.create_user(username='escalation-staff@example.com', email='escalation-staff@example.com', password='pass12345!', is_staff=True)
        mail.outbox = []
        self._run()
        self.overdue_booking.refresh_from_db()
        self.assertIsNone(self.overdue_booking.payment_escalated_at)
        self.assertFalse(any('needs attention' in m.subject.lower() for m in mail.outbox))

    def test_escalates_to_staff_once_past_the_threshold(self):
        staff = User.objects.create_user(username='escalation-staff2@example.com', email='escalation-staff2@example.com', password='pass12345!', is_staff=True)
        self.overdue_booking.start_date = timezone.localdate() - timedelta(days=10)
        self.overdue_booking.end_date = timezone.localdate() - timedelta(days=4)
        self.overdue_booking.save(update_fields=['start_date', 'end_date'])

        mail.outbox = []
        self._run()
        self.overdue_booking.refresh_from_db()
        self.assertIsNotNone(self.overdue_booking.payment_escalated_at)
        staff_emails = [m for m in mail.outbox if 'needs attention' in m.subject.lower()]
        self.assertEqual(len(staff_emails), 1)
        self.assertIn(staff.email, staff_emails[0].bcc)

    def test_escalation_notifies_admins_in_app(self):
        from notifications.models import Notification, NotificationEvent

        self.overdue_booking.start_date = timezone.localdate() - timedelta(days=10)
        self.overdue_booking.end_date = timezone.localdate() - timedelta(days=4)
        self.overdue_booking.save(update_fields=['start_date', 'end_date'])

        self._run()
        notification = Notification.objects.get(event=NotificationEvent.PAYMENT_ESCALATED)
        self.assertIn(str(self.overdue_booking.id), notification.message)

    def test_escalation_only_ever_fires_once(self):
        self.overdue_booking.start_date = timezone.localdate() - timedelta(days=10)
        self.overdue_booking.end_date = timezone.localdate() - timedelta(days=4)
        self.overdue_booking.save(update_fields=['start_date', 'end_date'])

        self._run()
        mail.outbox = []
        self._run()
        self.assertFalse(any('needs attention' in m.subject.lower() for m in mail.outbox))


class RemindUndepositedCashTests(APITestCase):
    """The driver-facing half of the undeposited-cash concern - unlike escalate_stuck_bookings
    (which only kicks in once a booking is already past its scheduled end date), this reminds a
    driver about cash they're still sitting on regardless of how much of the rental is left, so
    the gap of "collected on day one, no nudge until day five" can't happen."""

    def setUp(self):
        self.driver = Driver.objects.create(full_name='Cash Reminder Driver', is_active=True, email='cash-reminder-driver@example.com')
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='cash-reminder-client@example.com', password='pass12345!')
        # Ongoing, nowhere near its end date - escalate_stuck_bookings would ignore this entirely.
        self.booking = make_booking(
            self.customer, self.vehicle, driver=self.driver, status=BookingStatus.CONFIRMED,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=5),
        )

    def _run(self):
        from payments.services import remind_undeposited_cash

        remind_undeposited_cash()

    def _undeposited_payment(self, **overrides):
        defaults = dict(
            booking=self.booking, method=PaymentMethod.CASH, amount=Decimal('1000'),
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver,
        )
        defaults.update(overrides)
        return Payment.objects.create(**defaults)

    def test_no_reminder_before_the_grace_period_elapses(self):
        payment = self._undeposited_payment()
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_reminder_fires_once_the_grace_period_has_passed(self):
        payment = self._undeposited_payment()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=3))
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)
        self.assertTrue(any('deposit cash to paybill' in m.subject.lower() for m in mail.outbox))

    def test_works_even_though_the_booking_is_nowhere_near_its_end_date(self):
        # The whole point of this sweep - escalate_stuck_bookings would never touch this booking.
        payment = self._undeposited_payment()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=3))
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)

    def test_cooldown_prevents_an_immediate_second_reminder(self):
        payment = self._undeposited_payment(last_reminded_at=timezone.now())
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=3))
        mail.outbox = []
        self._run()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_deposited_payment_is_left_alone(self):
        payment = self._undeposited_payment()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=3))
        CashDeposit.objects.create(payment=payment, amount=payment.amount, mpesa_reference='QGH7ABC123')
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_non_cash_payment_is_left_alone(self):
        payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('1000'), status=PaymentStatus.SUCCESSFUL,
        )
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=3))
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)


class RemindPendingBankTransfersTests(APITestCase):
    """The bank-transfer counterpart to RemindUndepositedCashTests above - the gap this closes:
    unlike cash (an automatic driver nudge) or M-Pesa (resolves via callback or auto-expires), a
    declared bank transfer previously had zero automated follow-up until escalate_stuck_bookings
    kicked in days after the booking's own end date. Only staff, checking their own bank
    statement, can ever confirm one - no driver involved at all, so this fires regardless of
    whether the booking even has one assigned."""

    def setUp(self):
        User.objects.create_user(
            username='bank-reminder-staff@example.com', email='bank-reminder-staff@example.com',
            password='pass12345!', is_staff=True,
        )
        self.vehicle = make_vehicle(price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='bank-reminder-client@example.com', password='pass12345!')
        # Ongoing, nowhere near its end date - escalate_stuck_bookings would ignore this entirely.
        self.booking = make_booking(
            self.customer, self.vehicle, status=BookingStatus.CONFIRMED,
            start_date=timezone.localdate(), end_date=timezone.localdate() + timedelta(days=5),
        )

    def _run(self):
        from payments.services import remind_pending_bank_transfers

        remind_pending_bank_transfers()

    def _pending_transfer(self, **overrides):
        defaults = dict(
            booking=self.booking, method=PaymentMethod.BANK_TRANSFER, amount=Decimal('1000'),
            status=PaymentStatus.PENDING, note='REF12345',
        )
        defaults.update(overrides)
        return Payment.objects.create(**defaults)

    def test_no_reminder_before_the_grace_period_elapses(self):
        payment = self._pending_transfer()
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_reminder_fires_once_the_grace_period_has_passed(self):
        payment = self._pending_transfer()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)
        self.assertTrue(any('bank transfer awaiting confirmation' in m.subject.lower() for m in mail.outbox))
        self.assertTrue(any('REF12345' in m.body for m in mail.outbox))

    def test_works_even_though_the_booking_is_nowhere_near_its_end_date(self):
        # The whole point of this sweep - escalate_stuck_bookings would never touch this booking.
        payment = self._pending_transfer()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)

    def test_cooldown_prevents_an_immediate_second_reminder(self):
        payment = self._pending_transfer(last_reminded_at=timezone.now())
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        mail.outbox = []
        self._run()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_confirmed_transfer_is_left_alone(self):
        payment = self._pending_transfer(status=PaymentStatus.SUCCESSFUL)
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_non_bank_transfer_payment_is_left_alone(self):
        payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('1000'), status=PaymentStatus.PENDING,
        )
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        mail.outbox = []
        self._run()
        payment.refresh_from_db()
        self.assertIsNone(payment.last_reminded_at)

    def test_works_for_a_self_drive_booking_with_no_driver_at_all(self):
        # A bank transfer goes straight to SilverLake's own account - unlike cash, there's no
        # driver involved in the transaction to have made this depend on one being assigned.
        self.assertIsNone(self.booking.driver_id)
        payment = self._pending_transfer()
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(hours=5))
        self._run()
        payment.refresh_from_db()
        self.assertIsNotNone(payment.last_reminded_at)


class RemindAgingUnpaidPayoutsTests(APITestCase):
    """Once a with-driver booking completes, Booking._ensure_driver_payout creates a
    DriverPayout - but until this sweep, nothing ever prompted staff to actually verify or pay
    it. Same shape as RemindPendingBankTransfersTests above, just on a much slower clock (see
    PAYOUT_REMINDER_GRACE_PERIOD)."""

    def setUp(self):
        User.objects.create_user(
            username='payout-reminder-staff@example.com', email='payout-reminder-staff@example.com',
            password='pass12345!', is_staff=True,
        )
        self.driver = Driver.objects.create(full_name='Payout Driver', email='payout-driver@example.com', is_active=True)
        self.vehicle = make_vehicle(driver=self.driver)
        self.customer = User.objects.create_user(username='payout-reminder-client@example.com', password='pass12345!')
        self.booking = make_booking(self.customer, self.vehicle, driver=self.driver, status=BookingStatus.COMPLETED)
        mail.outbox = []

    def _run(self):
        from payments.services import remind_aging_unpaid_payouts

        remind_aging_unpaid_payouts()

    def _aging_payout(self, days_old=8, **overrides):
        defaults = dict(booking=self.booking, driver=self.driver, amount=Decimal('1000'), is_paid=False)
        defaults.update(overrides)
        payout = DriverPayout.objects.create(**defaults)
        DriverPayout.objects.filter(pk=payout.pk).update(created_at=timezone.now() - timedelta(days=days_old))
        payout.refresh_from_db()
        return payout

    def test_no_reminder_before_the_grace_period_elapses(self):
        payout = self._aging_payout(days_old=2)
        self._run()
        payout.refresh_from_db()
        self.assertIsNone(payout.aging_reminder_sent_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_reminder_fires_once_the_grace_period_has_passed(self):
        payout = self._aging_payout()
        self._run()
        payout.refresh_from_db()
        self.assertIsNotNone(payout.aging_reminder_sent_at)
        self.assertTrue(any('still unpaid' in m.subject.lower() for m in mail.outbox))
        self.assertTrue(any('Payout Driver' in m.body for m in mail.outbox))

    def test_cooldown_prevents_an_immediate_second_reminder(self):
        self._aging_payout(aging_reminder_sent_at=timezone.now())
        self._run()
        self.assertEqual(len(mail.outbox), 0)

    def test_a_paid_payout_is_left_alone(self):
        payout = self._aging_payout(is_paid=True, paid_at=timezone.now())
        self._run()
        payout.refresh_from_db()
        self.assertIsNone(payout.aging_reminder_sent_at)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_voided_payout_is_left_alone(self):
        self._aging_payout(is_voided=True, voided_at=timezone.now())
        self._run()
        self.assertEqual(len(mail.outbox), 0)

    def test_needs_verification_wording_when_still_unverified(self):
        self._aging_payout(needs_verification=True, is_verified=False)
        self._run()
        self.assertTrue(any('awaiting verification' in m.body.lower() for m in mail.outbox))

    def test_ready_to_pay_wording_once_already_verified(self):
        self._aging_payout(needs_verification=True, is_verified=True)
        self._run()
        self.assertFalse(any('awaiting verification' in m.body.lower() for m in mail.outbox))
        self.assertTrue(any('sat unpaid for a while' in m.body.lower() for m in mail.outbox))

    def test_notification_is_platform_wide_for_an_individually_driver_owned_vehicle(self):
        from notifications.models import Notification, NotificationEvent

        self._aging_payout()
        self._run()
        notification = Notification.objects.get(event=NotificationEvent.PAYOUT_AGING)
        self.assertIsNone(notification.organization)

    def test_notification_is_organization_scoped_for_a_fleet_partner_owned_vehicle(self):
        from notifications.models import Notification, NotificationEvent

        partner = FleetPartner.objects.create(name='Acme Fleet', contact_email='acme@example.com')
        partner_vehicle = make_vehicle(owner=partner, is_company_owned=False)
        partner_booking = make_booking(self.customer, partner_vehicle, status=BookingStatus.COMPLETED)
        payout = DriverPayout.objects.create(
            booking=partner_booking, organization=partner, amount=Decimal('500'), is_paid=False,
        )
        DriverPayout.objects.filter(pk=payout.pk).update(created_at=timezone.now() - timedelta(days=8))
        self._run()
        notification = Notification.objects.get(event=NotificationEvent.PAYOUT_AGING)
        self.assertEqual(notification.organization, partner)
        self.assertTrue(any('Acme Fleet' in m.body for m in mail.outbox))


class RedeemReferralCreditTests(APITestCase):
    """A customer applying their own referral credit toward their own booking - see
    payments.services.redeem_referral_credit. The driver's own payout is based on total_amount
    regardless of payment method, so these tests also confirm a credit-covered booking still
    queues the driver's full payout once otherwise fully paid."""

    def setUp(self):
        from accounts.models import CustomerProfile, ReferralCredit, ReferralSettings

        self.ReferralCredit = ReferralCredit
        self.REFERRAL_CREDIT_AMOUNT = ReferralSettings.get_amount()

        self.driver = Driver.objects.create(full_name='Credit Driver', is_active=True)
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='credit-client@example.com', password='pass12345!')
        CustomerProfile.objects.create(user=self.customer)
        self.booking = make_booking(self.customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING)
        self.client.force_authenticate(user=self.customer)

    def _give_credit(self, count=1):
        for _ in range(count):
            self.ReferralCredit.objects.create(user=self.customer, amount=self.REFERRAL_CREDIT_AMOUNT)

    def test_redeeming_applies_a_whole_credit_as_a_successful_payment(self):
        self._give_credit(1)
        response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Decimal(str(response.data['amount'])), self.REFERRAL_CREDIT_AMOUNT)

        payment = Payment.objects.get(booking=self.booking, method=PaymentMethod.CREDIT)
        self.assertEqual(payment.status, PaymentStatus.SUCCESSFUL)
        self.assertEqual(payment.amount, self.REFERRAL_CREDIT_AMOUNT)

    def test_redeeming_marks_the_credit_as_redeemed_against_this_booking(self):
        self._give_credit(1)
        self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')

        credit = self.ReferralCredit.objects.get(user=self.customer)
        self.assertTrue(credit.is_redeemed)
        self.assertEqual(credit.redeemed_booking_id, self.booking.id)

    def test_only_whole_credits_fitting_the_balance_are_applied(self):
        # Two credits (1000) available, against a booking with only 700 outstanding entirely -
        # only one whole 500 credit fits, the other stays unredeemed for a future booking.
        today = timezone.localdate()
        small_booking = make_booking(
            self.customer, self.vehicle, driver=self.driver, status=BookingStatus.PENDING,
            total_amount=Decimal('700'), start_date=today + timedelta(days=30), end_date=today + timedelta(days=32),
        )
        self._give_credit(2)
        response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': small_booking.id}, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Decimal(str(response.data['amount'])), self.REFERRAL_CREDIT_AMOUNT)
        self.assertEqual(self.ReferralCredit.objects.filter(user=self.customer, redeemed_booking__isnull=True).count(), 1)

    def test_redeeming_with_no_available_credit_is_rejected(self):
        response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn("don't have any referral credit", response.data['detail'])

    def test_cannot_redeem_against_someone_elses_booking(self):
        other_customer = User.objects.create_user(username='other-credit-client@example.com', password='pass12345!')
        self._give_credit(1)
        self.client.force_authenticate(user=other_customer)

        response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_unauthenticated_request_is_rejected(self):
        self.client.force_authenticate(user=None)
        response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_redeeming_enough_credit_to_fully_cover_the_deposit_confirms_the_booking(self):
        self._give_credit(count=int(self.booking.deposit_amount // self.REFERRAL_CREDIT_AMOUNT) + 1)
        self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.CONFIRMED)

    def test_credit_covered_booking_still_queues_the_drivers_full_payout_once_fully_paid(self):
        total = self.booking.total_amount
        credit_count = int(-(-total // self.REFERRAL_CREDIT_AMOUNT))  # ceil division
        self._give_credit(credit_count)

        # Redeem repeatedly until the balance can't absorb another whole credit.
        for _ in range(credit_count):
            response = self.client.post('/api/payments/referral-credit/redeem/', {'booking': self.booking.id}, format='json')
            if response.status_code != 201:
                break

        self.booking.refresh_from_db()
        if self.booking.balance_due > 0:
            Payment.objects.create(booking=self.booking, amount=self.booking.balance_due, status=PaymentStatus.SUCCESSFUL)
            self.booking.confirm_if_deposit_met()

        self.assertEqual(self.booking.balance_due, Decimal('0'))
        self.assertEqual(self.booking.driver_payout.amount, self.booking.driver_payout_amount)
        self.assertEqual(len(mail.outbox), 0)


class PaymentExportTests(APITestCase):
    """CSV download of the payment log for accounting/reconciliation work outside the app -
    reuses PaymentViewSet.get_queryset(), so it inherits the same org-scoping and search/method/
    status filters the list view already has."""

    def setUp(self):
        import csv
        self.csv = csv

        self.staff = User.objects.create_user(username='export-staff@example.com', password='pass12345!', is_staff=True)
        self.customer = User.objects.create_user(username='export-customer@example.com', password='pass12345!')
        self.vehicle = make_vehicle(price_per_day=Decimal('1000'))
        self.booking = make_booking(self.customer, self.vehicle, status=BookingStatus.PENDING)
        self.payment = Payment.objects.create(
            booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('500'),
            status=PaymentStatus.SUCCESSFUL, mpesa_receipt_number='ABC123',
        )

    def _rows(self, response):
        content = response.content.decode('utf-8')
        return list(self.csv.reader(content.splitlines()))

    def test_staff_can_export_payments_as_csv(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.get('/api/payments/export/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv')
        rows = self._rows(response)
        self.assertEqual(rows[0][0], 'ID')
        self.assertEqual(len(rows), 2)  # header + one payment
        self.assertIn('ABC123', rows[1])

    def test_plain_customer_cannot_export_payments(self):
        self.client.force_authenticate(user=self.customer)
        response = self.client.get('/api/payments/export/')
        self.assertEqual(response.status_code, 403)

    def test_date_range_narrows_the_export(self):
        self.client.force_authenticate(user=self.staff)
        far_future = (timezone.now() + timedelta(days=3650)).date().isoformat()
        response = self.client.get(f'/api/payments/export/?start_date={far_future}')
        rows = self._rows(response)
        self.assertEqual(len(rows), 1)  # header only - no payment created that far out

    def test_malformed_date_is_rejected(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.get('/api/payments/export/?start_date=not-a-date')
        self.assertEqual(response.status_code, 400)

    def test_org_admin_only_exports_their_own_organizations_payments(self):
        org = FleetPartner.objects.create(name='Export Org', platform_fee_percent=Decimal('10'))
        org_admin = User.objects.create_user(
            username='export-org-admin@example.com', password='pass12345!', is_staff=True, is_superuser=True,
        )
        StaffOrganization.objects.create(user=org_admin, organization=org)
        self.client.force_authenticate(user=org_admin)
        response = self.client.get('/api/payments/export/')
        rows = self._rows(response)
        self.assertEqual(len(rows), 1)  # header only - this payment belongs to a different org


def _make_fully_paid_payout(phone_number='0700000000', organization=None):
    """A DriverPayout that doesn't need verification (an M-Pesa-sourced payment, not cash/card -
    see Booking._ensure_driver_payout) - the baseline fixture most disbursement tests build on."""
    if organization:
        driver = None
        vehicle = make_vehicle(price_per_day=Decimal('1000'), owner=organization, is_company_owned=False)
    else:
        driver = Driver.objects.create(full_name='Payout Driver', phone_number=phone_number, is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
    customer = User.objects.create_user(username=f'payout-client-{uuid.uuid4().hex[:8]}@example.com', password='pass12345!')
    booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)
    Payment.objects.create(
        booking=booking, method=PaymentMethod.MPESA, amount=booking.total_amount, status=PaymentStatus.SUCCESSFUL,
    )
    booking.confirm_if_deposit_met()
    return DriverPayout.objects.get(booking=booking)


class PayoutDisbursementServiceTests(APITestCase):
    """payments.services.initiate_payout_disbursement - the B2C counterpart to
    initiate_stk_push_payment, used to send a driver/FleetPartner's payout straight to their
    M-Pesa number instead of a staff member wiring it by hand."""

    def test_b2c_not_configured_gives_a_friendly_error(self):
        # No MPESA_B2C_* env vars are set in the test environment at all - this is the default,
        # "still on manual Mark Paid" state most deployments start in.
        payout = _make_fully_paid_payout()
        with self.assertRaises(PaymentValidationError) as ctx:
            initiate_payout_disbursement(payout)
        self.assertIn('not configured', str(ctx.exception))

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_successful_disbursement_stores_the_conversation_id(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_20260721_0000abc123'}
        payout = _make_fully_paid_payout()
        initiate_payout_disbursement(payout)
        payout.refresh_from_db()
        self.assertEqual(payout.b2c_conversation_id, 'AG_20260721_0000abc123')
        self.assertFalse(payout.is_paid)  # still pending until the result callback confirms it
        self.assertIsNone(payout.b2c_failed_at)
        mock_b2c.assert_called_once()
        self.assertEqual(mock_b2c.call_args.kwargs['phone_number'], '254700000000')

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_driver_phone_number_is_normalized_from_leading_zero(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_1'}
        payout = _make_fully_paid_payout(phone_number='0712345678')
        initiate_payout_disbursement(payout)
        self.assertEqual(mock_b2c.call_args.kwargs['phone_number'], '254712345678')

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_organization_payout_uses_payout_phone_number(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_1'}
        org = FleetPartner.objects.create(
            name='Disbursement Org', platform_fee_percent=Decimal('10'), payout_phone_number='254733000000',
        )
        payout = _make_fully_paid_payout(organization=org)
        initiate_payout_disbursement(payout)
        self.assertEqual(mock_b2c.call_args.kwargs['phone_number'], '254733000000')

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_recipient_with_no_phone_number_is_rejected(self, mock_b2c):
        payout = _make_fully_paid_payout(phone_number='')
        with self.assertRaises(PaymentValidationError) as ctx:
            initiate_payout_disbursement(payout)
        self.assertIn('no valid M-Pesa number', str(ctx.exception))
        mock_b2c.assert_not_called()

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_already_paid_payout_is_rejected(self, mock_b2c):
        payout = _make_fully_paid_payout()
        payout.mark_paid()
        with self.assertRaises(PaymentValidationError):
            initiate_payout_disbursement(payout)
        mock_b2c.assert_not_called()

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_voided_payout_is_rejected(self, mock_b2c):
        payout = _make_fully_paid_payout()
        payout.void()
        with self.assertRaises(PaymentValidationError):
            initiate_payout_disbursement(payout)
        mock_b2c.assert_not_called()

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_unverified_cash_sourced_payout_is_rejected(self, mock_b2c):
        driver = Driver.objects.create(full_name='Cash Payout Driver', phone_number='0700000001', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='cash-payout-client@example.com', password='pass12345!')
        booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)
        Payment.objects.create(
            booking=booking, method=PaymentMethod.CASH, amount=booking.total_amount,
            status=PaymentStatus.SUCCESSFUL, recorded_by_driver=driver,
        )
        booking.confirm_if_deposit_met()
        payout = DriverPayout.objects.get(booking=booking)
        self.assertTrue(payout.needs_verification and not payout.is_verified)

        with self.assertRaises(PaymentValidationError) as ctx:
            initiate_payout_disbursement(payout)
        self.assertIn('must be verified', str(ctx.exception))
        mock_b2c.assert_not_called()


class PayoutDisbursementAdminActionTests(APITestCase):
    """/api/admin/payouts/<id>/disburse/ - the button-facing side of
    initiate_payout_disbursement, gated the same superadmin-only tier as mark-paid/verify."""

    def setUp(self):
        self.superadmin = User.objects.create_superuser(username='disburse-super@example.com', password='pass12345!')
        self.staff = User.objects.create_user(username='disburse-staff@example.com', password='pass12345!', is_staff=True)
        self.payout = _make_fully_paid_payout()

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_superadmin_can_disburse(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_1'}
        self.client.force_authenticate(user=self.superadmin)
        response = self.client.post(f'/api/admin/payouts/{self.payout.id}/disburse/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['b2c_conversation_id'], 'AG_1')

    def test_support_staff_cannot_disburse(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/admin/payouts/{self.payout.id}/disburse/')
        self.assertEqual(response.status_code, 403)

    def test_not_configured_returns_a_400_not_a_500(self):
        self.client.force_authenticate(user=self.superadmin)
        response = self.client.post(f'/api/admin/payouts/{self.payout.id}/disburse/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('not configured', response.json()['detail'])


class MpesaB2cResultCallbackTests(APITestCase):
    """/api/payments/mpesa/b2c-result/<secret>/ - Safaricom's async confirmation of a payout
    disbursement (see initiate_payout_disbursement), sharing the same secret-guarded pattern as
    the customer-facing STK Push callback (MpesaCallbackSecurityTests)."""

    def setUp(self):
        self.payout = _make_fully_paid_payout()
        self.payout.b2c_conversation_id = 'AG_real_conversation'
        self.payout.save(update_fields=['b2c_conversation_id'])

    def _result_body(self, conversation_id, result_code=0, receipt='NLJ7RT61SV'):
        body = {
            'Result': {
                'ResultCode': result_code,
                'ResultDesc': 'The service request is processed successfully.' if result_code == 0 else 'Insufficient funds.',
                'ConversationID': conversation_id,
            }
        }
        if result_code == 0:
            body['Result']['ResultParameters'] = {
                'ResultParameter': [{'Key': 'TransactionReceipt', 'Value': receipt}]
            }
        return body

    @patch('payments.views.config')
    def test_wrong_secret_is_rejected_and_payout_is_untouched(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            '/api/payments/mpesa/b2c-result/wrong-secret/',
            self._result_body('AG_real_conversation'), format='json',
        )
        self.assertEqual(response.status_code, 404)
        self.payout.refresh_from_db()
        self.assertFalse(self.payout.is_paid)

    @patch('payments.views.config')
    def test_successful_result_marks_the_payout_paid(self, mock_config):
        mail.outbox = []
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/b2c-result/{REAL_SECRET}/',
            self._result_body('AG_real_conversation', result_code=0, receipt='QGH7XXXXXX'), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.payout.refresh_from_db()
        self.assertTrue(self.payout.is_paid)
        self.assertEqual(self.payout.payout_reference, 'QGH7XXXXXX')
        self.assertIsNotNone(self.payout.paid_at)

    @patch('payments.views.config')
    def test_failed_result_marks_the_payout_as_failed_not_paid(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/b2c-result/{REAL_SECRET}/',
            self._result_body('AG_real_conversation', result_code=1), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.payout.refresh_from_db()
        self.assertFalse(self.payout.is_paid)
        self.assertIsNotNone(self.payout.b2c_failed_at)
        self.assertIn('Insufficient funds', self.payout.notes)

    @patch('payments.views.config')
    def test_unknown_conversation_id_is_ignored_gracefully(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/b2c-result/{REAL_SECRET}/',
            self._result_body('AG_never_heard_of_it', result_code=0), format='json',
        )
        self.assertEqual(response.status_code, 200)


def _make_pending_refund(customer_phone='254700000000'):
    """A Refund auto-created by cancelling a paid booking (see Booking.mark_cancelled) - the
    baseline fixture refund-disbursement tests build on."""
    vehicle = make_vehicle(price_per_day=Decimal('1000'))
    customer = User.objects.create_user(username=f'refund-b2c-{uuid.uuid4().hex[:8]}@example.com', password='pass12345!')
    booking = make_booking(customer, vehicle, status=BookingStatus.PENDING, customer_phone=customer_phone)
    Payment.objects.create(
        booking=booking, method=PaymentMethod.MPESA, amount=booking.deposit_amount, status=PaymentStatus.SUCCESSFUL,
    )
    booking.mark_cancelled()
    return Refund.objects.get(booking=booking)


class RefundDisbursementServiceTests(APITestCase):
    """payments.services.initiate_refund_disbursement - the B2C counterpart to
    initiate_payout_disbursement, used to send a cancelled booking's refund straight to the
    customer's own M-Pesa number instead of a staff member wiring it by hand."""

    def test_b2c_not_configured_gives_a_friendly_error(self):
        refund = _make_pending_refund()
        with self.assertRaises(PaymentValidationError) as ctx:
            initiate_refund_disbursement(refund)
        self.assertIn('not configured', str(ctx.exception))

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_successful_disbursement_stores_the_conversation_id(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_refund_1'}
        refund = _make_pending_refund()
        initiate_refund_disbursement(refund)
        refund.refresh_from_db()
        self.assertEqual(refund.b2c_conversation_id, 'AG_refund_1')
        self.assertNotEqual(refund.status, 'issued')  # still pending until the result callback confirms it
        self.assertIsNone(refund.b2c_failed_at)
        mock_b2c.assert_called_once()
        self.assertEqual(mock_b2c.call_args.kwargs['phone_number'], '254700000000')

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_customer_phone_number_is_used_as_is_when_already_normalized(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_1'}
        refund = _make_pending_refund(customer_phone='254712345678')
        initiate_refund_disbursement(refund)
        self.assertEqual(mock_b2c.call_args.kwargs['phone_number'], '254712345678')

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_already_issued_refund_is_rejected(self, mock_b2c):
        refund = _make_pending_refund()
        refund.mark_issued()
        with self.assertRaises(PaymentValidationError):
            initiate_refund_disbursement(refund)
        mock_b2c.assert_not_called()


class RefundDisbursementAdminActionTests(APITestCase):
    """/api/admin/refunds/<id>/disburse/ - the button-facing side of
    initiate_refund_disbursement, gated the same superadmin-only tier as mark-issued."""

    def setUp(self):
        self.superadmin = User.objects.create_superuser(username='refund-disburse-super@example.com', password='pass12345!')
        self.staff = User.objects.create_user(username='refund-disburse-staff@example.com', password='pass12345!', is_staff=True)
        self.refund = _make_pending_refund()

    @patch('payments.services.mpesa.initiate_b2c_payment')
    def test_superadmin_can_disburse(self, mock_b2c):
        mock_b2c.return_value = {'ConversationID': 'AG_1'}
        self.client.force_authenticate(user=self.superadmin)
        response = self.client.post(f'/api/admin/refunds/{self.refund.id}/disburse/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['b2c_conversation_id'], 'AG_1')

    def test_support_staff_cannot_disburse(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/admin/refunds/{self.refund.id}/disburse/')
        self.assertEqual(response.status_code, 403)

    def test_not_configured_returns_a_400_not_a_500(self):
        self.client.force_authenticate(user=self.superadmin)
        response = self.client.post(f'/api/admin/refunds/{self.refund.id}/disburse/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('not configured', response.json()['detail'])


class MpesaB2cResultRefundTests(APITestCase):
    """The shared mpesa_b2c_result callback (see MpesaB2cResultCallbackTests above for the
    driver-payout side) also resolves a Refund by its own b2c_conversation_id."""

    def setUp(self):
        self.refund = _make_pending_refund()
        self.refund.b2c_conversation_id = 'AG_real_refund_conversation'
        self.refund.save(update_fields=['b2c_conversation_id'])

    def _result_body(self, conversation_id, result_code=0, receipt='NLJ7RT61SV'):
        body = {
            'Result': {
                'ResultCode': result_code,
                'ResultDesc': 'The service request is processed successfully.' if result_code == 0 else 'Insufficient funds.',
                'ConversationID': conversation_id,
            }
        }
        if result_code == 0:
            body['Result']['ResultParameters'] = {
                'ResultParameter': [{'Key': 'TransactionReceipt', 'Value': receipt}]
            }
        return body

    @patch('payments.views.config')
    def test_successful_result_marks_the_refund_issued(self, mock_config):
        mail.outbox = []
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/b2c-result/{REAL_SECRET}/',
            self._result_body('AG_real_refund_conversation', result_code=0, receipt='QGH7XXXXXX'), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.refund.refresh_from_db()
        self.assertEqual(self.refund.status, 'issued')
        self.assertEqual(self.refund.reference, 'QGH7XXXXXX')
        self.assertIsNotNone(self.refund.issued_at)

    @patch('payments.views.config')
    def test_failed_result_marks_the_refund_as_failed_not_issued(self, mock_config):
        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        response = self.client.post(
            f'/api/payments/mpesa/b2c-result/{REAL_SECRET}/',
            self._result_body('AG_real_refund_conversation', result_code=1), format='json',
        )
        self.assertEqual(response.status_code, 200)
        self.refund.refresh_from_db()
        self.assertNotEqual(self.refund.status, 'issued')
        self.assertIsNotNone(self.refund.b2c_failed_at)
        self.assertIn('Insufficient funds', self.refund.notes)


class ClientDeclareBankTransferPaymentTests(APITestCase):
    """The client self-declaring a direct bank transfer to SilverLake's own account, from the
    same no-login pay page used for M-Pesa/cash - unlike cash, this needs no driver at all, since
    the money never passes through one. Only records what the client says they've sent; staff
    still have to separately confirm it actually landed (see AdminConfirmBankTransferTests)
    before it counts toward the balance."""

    def setUp(self):
        vehicle = make_vehicle(price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='bank-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, status=BookingStatus.PENDING)

    def _url(self, booking=None):
        return f'/api/pay/{(booking or self.booking).customer_token}/declare-bank-transfer/'

    def test_client_can_declare_a_bank_transfer_with_no_driver_assigned(self):
        self.assertIsNone(self.booking.driver_id)
        response = self.client.post(
            self._url(), {'amount': str(self.booking.deposit_amount), 'reference': 'QGH7XXXXXX'}, format='json',
        )
        self.assertEqual(response.status_code, 201)

        payment = Payment.objects.get(booking=self.booking)
        self.assertEqual(payment.method, PaymentMethod.BANK_TRANSFER)
        self.assertEqual(payment.status, PaymentStatus.PENDING)
        self.assertIsNone(payment.recorded_by_driver_id)
        self.assertEqual(Decimal(str(payment.amount)), self.booking.deposit_amount)
        self.assertEqual(payment.note, 'QGH7XXXXXX')

        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.PENDING)  # not confirmed until staff confirm

    def test_client_can_declare_a_bank_transfer_with_a_driver_assigned_too(self):
        driver = Driver.objects.create(full_name='Bank Transfer Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='bank-client-2@example.com', password='pass12345!')
        booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)

        response = self.client.post(
            self._url(booking), {'amount': str(booking.deposit_amount), 'reference': 'QGH7XXXXXX'}, format='json',
        )
        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get(booking=booking)
        self.assertEqual(payment.method, PaymentMethod.BANK_TRANSFER)

    def test_declared_bank_transfer_appears_as_pending_on_the_pay_page(self):
        self.client.post(
            self._url(), {'amount': str(self.booking.deposit_amount), 'reference': 'QGH7XXXXXX'}, format='json',
        )
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/')
        pending = response.json()['pending_payments']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['method'], 'bank_transfer')
        self.assertEqual(pending[0]['note'], 'QGH7XXXXXX')

    def test_cannot_declare_an_amount_exceeding_the_balance_due(self):
        response = self.client.post(
            self._url(), {'amount': str(self.booking.total_amount + 1), 'reference': 'QGH7XXXXXX'}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_cannot_declare_a_zero_or_negative_amount(self):
        for bad_amount in ('0', '-500'):
            response = self.client.post(
                self._url(), {'amount': bad_amount, 'reference': 'QGH7XXXXXX'}, format='json',
            )
            self.assertEqual(response.status_code, 400, f'amount={bad_amount} should have been rejected')
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_cannot_declare_without_a_reference(self):
        response = self.client.post(self._url(), {'amount': str(self.booking.deposit_amount)}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_cannot_declare_with_a_reference_shorter_than_4_characters(self):
        response = self.client.post(
            self._url(), {'amount': str(self.booking.deposit_amount), 'reference': 'abc'}, format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Payment.objects.filter(booking=self.booking).exists())

    def test_last_4_digits_are_accepted_as_a_reference(self):
        response = self.client.post(
            self._url(), {'amount': str(self.booking.deposit_amount), 'reference': '7XXX'}, format='json',
        )
        self.assertEqual(response.status_code, 201)
        payment = Payment.objects.get(booking=self.booking)
        self.assertEqual(payment.note, '7XXX')

    def test_wrong_token_is_a_404(self):
        response = self.client.post(
            f'/api/pay/{uuid.uuid4()}/declare-bank-transfer/', {'amount': '100', 'reference': 'QGH7XXXXXX'}, format='json',
        )
        self.assertEqual(response.status_code, 404)


class AdminConfirmBankTransferTests(APITestCase):
    """Staff confirming a customer-declared bank transfer actually landed - checked against the
    real bank statement by hand, unlike cash (which the driver confirms, since they're the one
    who physically received it) there's no driver in a bank transfer at all to confirm it
    instead."""

    def setUp(self):
        self.staff = User.objects.create_user(username='banktransfer-staff@example.com', password='pass12345!', is_staff=True)
        vehicle = make_vehicle(price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(
            username='bank-confirm-client@example.com', email='bank-confirm-client@example.com', password='pass12345!',
        )
        self.booking = make_booking(self.customer, vehicle, status=BookingStatus.PENDING)
        self.client.post(
            f'/api/pay/{self.booking.customer_token}/declare-bank-transfer/',
            {'amount': str(self.booking.deposit_amount), 'reference': 'QGH7XXXXXX'}, format='json',
        )
        self.payment = Payment.objects.get(booking=self.booking)

    def test_staff_can_confirm_a_pending_bank_transfer(self):
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{self.payment.id}/confirm-bank-transfer/')
        self.assertEqual(response.status_code, 200)

        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, PaymentStatus.SUCCESSFUL)
        self.booking.refresh_from_db()
        self.assertEqual(self.booking.status, BookingStatus.CONFIRMED)

    def test_confirming_a_bank_transfer_emails_the_customer(self):
        mail.outbox = []
        self.client.force_authenticate(user=self.staff)
        self.client.post(f'/api/payments/{self.payment.id}/confirm-bank-transfer/')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('bank-confirm-client@example.com', mail.outbox[0].to)
        self.assertNotIn('your driver', mail.outbox[0].body)

    def test_cannot_confirm_bank_transfer_action_on_a_cash_payment(self):
        driver = Driver.objects.create(full_name='Wrong Method Driver', is_active=True, cash_payments_enabled=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='wrong-method-client@example.com', password='pass12345!')
        booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING)
        cash_payment = declare_offline_payment(booking, PaymentMethod.CASH, booking.deposit_amount, driver=driver)

        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{cash_payment.id}/confirm-bank-transfer/')
        self.assertEqual(response.status_code, 400)

    def test_unauthenticated_user_cannot_confirm_a_bank_transfer(self):
        response = self.client.post(f'/api/payments/{self.payment.id}/confirm-bank-transfer/')
        self.assertEqual(response.status_code, 401)

    def test_already_confirmed_bank_transfer_cannot_be_confirmed_again(self):
        self.client.force_authenticate(user=self.staff)
        self.client.post(f'/api/payments/{self.payment.id}/confirm-bank-transfer/')
        response = self.client.post(f'/api/payments/{self.payment.id}/confirm-bank-transfer/')
        self.assertEqual(response.status_code, 400)


class BankTransferReferenceReuseFlagTests(APITestCase):
    """A soft, staff-facing warning (never a hard rejection at declare time - see
    payments.serializers.PaymentSerializer.get_reference_reused) when the same reference string
    shows up on more than one bank transfer - a short reference (as little as the last 4
    characters) can genuinely recur by coincidence across unrelated real transactions, so this
    only ever informs, never blocks."""

    def setUp(self):
        self.staff = User.objects.create_user(username='ref-reuse-staff@example.com', password='pass12345!', is_staff=True)
        vehicle = make_vehicle(price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='ref-reuse-client@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, status=BookingStatus.PENDING)

    def test_reference_used_only_once_is_not_flagged(self):
        payment = declare_offline_payment(
            self.booking, PaymentMethod.BANK_TRANSFER, self.booking.deposit_amount, driver=None, note='UNIQ001A',
        )
        self.client.force_authenticate(user=self.staff)
        response = self.client.get(f'/api/payments/{payment.id}/')
        self.assertFalse(response.json()['reference_reused'])

    def test_reference_used_on_two_payments_is_flagged_on_both(self):
        other_customer = User.objects.create_user(username='ref-reuse-other@example.com', password='pass12345!')
        other_vehicle = make_vehicle(name='Ref Reuse Car', price_per_day=Decimal('1000'))
        other_booking = make_booking(other_customer, other_vehicle, status=BookingStatus.PENDING)

        payment_a = declare_offline_payment(
            self.booking, PaymentMethod.BANK_TRANSFER, self.booking.deposit_amount, driver=None, note='DUPE001A',
        )
        payment_b = declare_offline_payment(
            other_booking, PaymentMethod.BANK_TRANSFER, other_booking.deposit_amount, driver=None, note='DUPE001A',
        )

        self.client.force_authenticate(user=self.staff)
        response_a = self.client.get(f'/api/payments/{payment_a.id}/')
        response_b = self.client.get(f'/api/payments/{payment_b.id}/')
        self.assertTrue(response_a.json()['reference_reused'])
        self.assertTrue(response_b.json()['reference_reused'])

    def test_a_reused_reference_can_still_be_declared_and_confirmed(self):
        # The whole point - this must never be a hard block.
        other_customer = User.objects.create_user(username='ref-reuse-other-2@example.com', password='pass12345!')
        other_vehicle = make_vehicle(name='Ref Reuse Car 2', price_per_day=Decimal('1000'))
        other_booking = make_booking(other_customer, other_vehicle, status=BookingStatus.PENDING)
        declare_offline_payment(
            self.booking, PaymentMethod.BANK_TRANSFER, self.booking.deposit_amount, driver=None, note='SAME4',
        )

        response = self.client.post(
            f'/api/pay/{other_booking.customer_token}/declare-bank-transfer/',
            {'amount': str(other_booking.deposit_amount), 'reference': 'SAME4'}, format='json',
        )
        self.assertEqual(response.status_code, 201)

        payment = Payment.objects.get(booking=other_booking)
        self.client.force_authenticate(user=self.staff)
        response = self.client.post(f'/api/payments/{payment.id}/confirm-bank-transfer/')
        self.assertEqual(response.status_code, 200)

    def test_reference_matching_a_cash_payments_note_is_not_flagged(self):
        # Only bank transfers are compared against each other - a cash payment's `note` is a
        # free-text driver comment, not a transaction reference, so it's a meaningless collision.
        cash_driver = Driver.objects.create(full_name='Ref Reuse Driver', is_active=True, cash_payments_enabled=True)
        vehicle = make_vehicle(name='Ref Reuse Cash Car', driver=cash_driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='ref-reuse-cash-client@example.com', password='pass12345!')
        cash_booking = make_booking(customer, vehicle, driver=cash_driver, status=BookingStatus.PENDING)
        declare_offline_payment(cash_booking, PaymentMethod.CASH, Decimal('10'), driver=cash_driver, note='SAME4')
        bank_payment = declare_offline_payment(
            self.booking, PaymentMethod.BANK_TRANSFER, self.booking.deposit_amount, driver=None, note='SAME4',
        )
        self.client.force_authenticate(user=self.staff)
        response = self.client.get(f'/api/payments/{bank_payment.id}/')
        self.assertFalse(response.json()['reference_reused'])


# --- Invoices (payments.invoices / payments.invoice_views) -----------------------------------------

def _stk_ok(*args, **kwargs):
    return {'CheckoutRequestID': f'ws_CO_invoice_{uuid.uuid4().hex[:8]}', 'ResponseCode': '0'}


class InvoiceTests(APITestCase):
    """Rentipay-style invoices: staff raise and send a numbered invoice, the client pays it at a
    private link with an M-Pesa prompt that lands in the company Paybill/bank account."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Invoice Driver', is_active=True)
        self.vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='invoice-client@example.com', password='pass12345!')
        self.customer = customer
        self.booking = make_booking(
            customer, self.vehicle, driver=driver, status=BookingStatus.PENDING,
            customer_phone='254712345678', customer_email='client@example.com',
        )
        self.staff = User.objects.create_user(username='invoice-staff@example.com', password='pass12345!', is_staff=True)
        set_company_paybill()

    def _create(self, **data):
        self.client.force_authenticate(self.staff)
        response = self.client.post('/api/admin/invoices/', {'booking': self.booking.pk, **data}, format='json')
        self.client.force_authenticate(None)
        return response

    def _invoice(self, **data):
        from .models import Invoice

        response = self._create(**data)
        self.assertEqual(response.status_code, 201, response.data)
        return Invoice.objects.get(pk=response.data['id'])

    # Raising

    def test_staff_create_numbered_invoice_for_the_balance_with_booking_contacts(self):
        response = self._create()
        self.assertEqual(response.status_code, 201)
        self.assertRegex(response.data['number'], r'^SL-INV-\d{4}-\d{4}$')
        self.assertEqual(Decimal(response.data['amount']), self.booking.balance_due)
        self.assertEqual(response.data['phone_number'], '254712345678')
        self.assertEqual(response.data['email'], 'client@example.com')
        self.assertEqual(response.data['status'], 'unpaid')
        self.assertIn('/invoice/', response.data['url'])

    def test_typed_phone_is_normalised_and_a_bad_one_refused(self):
        self.assertEqual(self._create(phone_number='0722 000 111').data['phone_number'], '254722000111')
        self.assertEqual(self._create(phone_number='12345').status_code, 400)

    def test_customers_cannot_raise_invoices(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post('/api/admin/invoices/', {'booking': self.booking.pk}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_org_staff_cannot_invoice_another_fleets_booking(self):
        org = FleetPartner.objects.create(name='Other Fleet', platform_fee_percent=Decimal('10'))
        org_staff = User.objects.create_user(username='other-fleet@example.com', password='pass12345!', is_staff=True)
        StaffOrganization.objects.create(user=org_staff, organization=org)
        self.client.force_authenticate(org_staff)
        response = self.client.post('/api/admin/invoices/', {'booking': self.booking.pk}, format='json')
        self.assertEqual(response.status_code, 404)

    # The client's link

    def test_public_link_shows_the_bill_with_the_phone_masked(self):
        invoice = self._invoice()
        response = self.client.get(f'/api/invoices/{invoice.token}/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['number'], invoice.number)
        self.assertEqual(response.data['phone_masked'], '0712 ••• 678')
        self.assertNotIn('254712345678', str(response.data))
        self.assertEqual(response.data['paybill_number'], '400200')
        self.assertFalse(response.data['can_prompt'])  # no Daraja keys in tests

    def test_cancelled_or_expired_link_is_not_found(self):
        from .models import INVOICE_LINK_LIFETIME, Invoice

        invoice = self._invoice()
        invoice.is_cancelled = True
        invoice.save()
        self.assertEqual(self.client.get(f'/api/invoices/{invoice.token}/').status_code, 404)
        old = self._invoice()
        Invoice.objects.filter(pk=old.pk).update(created_at=timezone.now() - INVOICE_LINK_LIFETIME - timedelta(days=1))
        self.assertEqual(self.client.get(f'/api/invoices/{old.token}/').status_code, 404)

    def test_pay_now_without_daraja_points_to_the_paybill(self):
        invoice = self._invoice()
        response = self.client.post(f'/api/invoices/{invoice.token}/pay/', {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('400200', response.data['detail'])

    @patch('payments.invoices.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.initiate_stk_push', side_effect=_stk_ok)
    def test_pay_now_prompts_the_typed_number_for_the_balance(self, mock_stk, _configured):
        invoice = self._invoice()
        response = self.client.post(f'/api/invoices/{invoice.token}/pay/', {'phone_number': '0733 111 222'}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        payment = Payment.objects.get(pk=response.data['payment_id'])
        self.assertEqual(payment.invoice, invoice)
        self.assertEqual(payment.phone_number, '254733111222')
        self.assertEqual(payment.amount, self.booking.balance_due)
        self.assertEqual(mock_stk.call_args.kwargs['phone_number'], '254733111222')

    @patch('payments.invoices.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.initiate_stk_push', side_effect=_stk_ok)
    def test_blank_phone_uses_the_number_on_the_invoice(self, mock_stk, _configured):
        invoice = self._invoice()
        response = self.client.post(f'/api/invoices/{invoice.token}/pay/', {}, format='json')
        self.assertEqual(response.status_code, 202)
        self.assertEqual(mock_stk.call_args.kwargs['phone_number'], '254712345678')

    @patch('payments.invoices.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.initiate_stk_push', side_effect=_stk_ok)
    def test_public_link_prompt_cap_per_hour(self, mock_stk, _configured):
        from .invoices import PROMPTS_PER_INVOICE_PER_HOUR

        invoice = self._invoice()
        for _ in range(PROMPTS_PER_INVOICE_PER_HOUR):
            Payment.objects.create(
                booking=self.booking, invoice=invoice, method=PaymentMethod.MPESA,
                amount=Decimal('1'), status=PaymentStatus.FAILED,
            )
        response = self.client.post(f'/api/invoices/{invoice.token}/pay/', {}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Too many', response.data['detail'])
        mock_stk.assert_not_called()

    @patch('payments.invoices.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.initiate_stk_push', side_effect=_stk_ok)
    def test_staff_can_send_the_prompt_to_the_clients_phone(self, mock_stk, _configured):
        invoice = self._invoice()
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            f'/api/admin/invoices/{invoice.pk}/prompt/', {'phone_number': '0799 000 111'},
            format='json',
        )
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(mock_stk.call_args.kwargs['phone_number'], '254799000111')
        invoice.refresh_from_db()
        self.assertEqual(invoice.phone_number, '254799000111')

    @patch('payments.invoices.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.initiate_stk_push', side_effect=_stk_ok)
    def test_corporate_invoice_can_be_paid_in_parts_below_the_deposit(self, mock_stk, _configured):
        from core.models import CorporateAccount

        self.booking.corporate_account = CorporateAccount.objects.create(name='Acme Ltd')
        self.booking.save()
        invoice = self._invoice()
        response = self.client.post(f'/api/invoices/{invoice.token}/pay/', {'amount': '1'}, format='json')
        self.assertEqual(response.status_code, 202, response.data)

    # Status

    def test_status_follows_the_booking_balance_and_due_date(self):
        invoice = self._invoice(due_date=str(timezone.localdate() - timedelta(days=1)))
        self.assertEqual(invoice.status, 'overdue')
        Payment.objects.create(
            booking=self.booking, invoice=invoice, method=PaymentMethod.MPESA,
            amount=self.booking.balance_due, status=PaymentStatus.SUCCESSFUL,
        )
        self.assertEqual(invoice.status, 'paid')
        self.assertEqual(invoice.balance_due, 0)

    # Sending

    @patch('notifications.sms.send_sms')
    def test_send_sms_carries_the_link_and_marks_it_sent(self, mock_sms):
        invoice = self._invoice()
        self.client.force_authenticate(self.staff)
        response = self.client.post(f'/api/admin/invoices/{invoice.pk}/send-sms/', {}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        phone, text = mock_sms.call_args.args
        self.assertEqual(phone, '254712345678')
        self.assertIn(invoice.number, text)
        self.assertIn(str(invoice.token), text)
        self.assertIn('sms', response.data['sent_via'])

    def test_send_email_attaches_the_pdf(self):
        invoice = self._invoice()
        self.client.force_authenticate(self.staff)
        response = self.client.post(f'/api/admin/invoices/{invoice.pk}/send-email/', {}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[-1]
        self.assertEqual(message.to, ['client@example.com'])
        pdfs = [a for a in message.attachments if getattr(a, 'filename', a[0] if isinstance(a, tuple) else '') == f'{invoice.number}.pdf']
        self.assertEqual(len(pdfs), 1)
        content = pdfs[0][1] if isinstance(pdfs[0], tuple) else pdfs[0].content
        self.assertTrue(content.startswith(b'%PDF'))

    def test_whatsapp_returns_a_prefilled_link(self):
        invoice = self._invoice()
        self.client.force_authenticate(self.staff)
        response = self.client.post(f'/api/admin/invoices/{invoice.pk}/whatsapp/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['whatsapp_url'].startswith('https://wa.me/254712345678?text='))

    def test_public_pdf(self):
        invoice = self._invoice()
        response = self.client.get(f'/api/invoices/{invoice.token}/pdf/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b'%PDF'))


class StkRoutingTests(TestCase):
    """MPESA_PAY_TO_BANK sends the prompt's money straight to the company bank account through
    its bank's Paybill - the Rentipay routing - instead of to MPESA_SHORTCODE."""

    def _push(self, pay_to_bank):
        from . import mpesa

        values = {
            'MPESA_SHORTCODE': '600999', 'MPESA_PASSKEY': 'key', 'MPESA_CALLBACK_URL': 'https://x.example/cb',
            'MPESA_CALLBACK_SECRET': 's', 'MPESA_PAY_TO_BANK': pay_to_bank,
        }

        def fake_config(name, default=None, cast=None):
            value = values.get(name, default)
            return cast(value) if cast and value is not None else value

        with patch('payments.mpesa.config', side_effect=fake_config), \
                patch('payments.mpesa.get_access_token', return_value='t'), \
                patch('payments.mpesa.requests.post') as mock_post:
            mock_post.return_value.json.return_value = {'CheckoutRequestID': 'ws'}
            mpesa.initiate_stk_push('254712345678', 100, 'SILVERLAKE-1', 'Booking 1 extra long text')
        return mock_post.call_args.kwargs['json']

    def test_pays_into_the_bank_account_when_enabled(self):
        set_company_paybill()
        payload = self._push(True)
        self.assertEqual(payload['BusinessShortCode'], '600999')
        self.assertEqual(payload['PartyB'], '400200')
        self.assertEqual(payload['AccountReference'], '01101465587001')
        self.assertLessEqual(len(payload['TransactionDesc']), 13)

    def test_pays_the_shortcode_by_default(self):
        payload = self._push(False)
        self.assertEqual(payload['PartyB'], '600999')
        self.assertEqual(payload['AccountReference'], 'SILVERLAKE-1')


class MpesaSettingsTests(APITestCase):
    """Admin > M-Pesa (Daraja): a platform superadmin saves the Daraja keys and where prompted
    payments go; once complete they take over from the MPESA_* env vars."""

    URL = '/api/admin/mpesa-settings/'
    KEYS = {
        'environment': 'production', 'shortcode': '600999', 'consumer_key': 'ck-live-abcdef123456',
        'consumer_secret': 'cs-live-secret', 'passkey': 'pk-live-passkey',
        'callback_url': 'https://api.silverlake.example/api/payments/mpesa/callback/',
        'pay_to_bank': True, 'paybill_number': '400200', 'account_number': '0110 1465 587001',
    }

    def setUp(self):
        self.super = User.objects.create_superuser(username='daraja-super@example.com', password='pass12345!')
        self.client.force_authenticate(self.super)
        # As on the live site behind nginx: the admin reaches the page over https.
        generic = self.client.generic
        self.client.generic = lambda *args, **kwargs: generic(*args, **{'secure': True, **kwargs})

    def _save(self, **extra):
        return self.client.patch(self.URL, {**self.KEYS, **extra}, format='json')

    def _pass_test(self):
        with patch('payments.mpesa.get_access_token', return_value='t'):
            self.client.post(f'{self.URL}test-connection/')

    def test_only_platform_superadmins(self):
        staff = User.objects.create_user(username='daraja-staff@example.com', password='x', is_staff=True)
        self.client.force_authenticate(staff)
        self.assertEqual(self.client.get(self.URL).status_code, 403)
        org = FleetPartner.objects.create(name='Daraja Org', platform_fee_percent=Decimal('10'))
        org_admin = User.objects.create_superuser(username='daraja-org@example.com', password='x')
        StaffOrganization.objects.create(user=org_admin, organization=org)
        self.client.force_authenticate(org_admin)
        self.assertEqual(self.client.get(self.URL).status_code, 403)

    def test_nothing_is_prefilled(self):
        from .mpesa import payment_destination

        data = self.client.get(self.URL).data
        self.assertEqual((data['paybill_number'], data['account_number'], data['bank_name']), ('', '', ''))
        self.assertEqual(payment_destination(), ('', ''))
        self.assertEqual(data['active_source'], 'env')
        self.assertTrue(data['is_enabled'])  # on by default - takes effect once keys pass the test

    def test_secrets_are_encrypted_and_never_sent_back(self):
        from django.db import connection

        response = self._save()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn('cs-live-secret', str(response.data))
        self.assertNotIn('pk-live-passkey', str(response.data))
        self.assertEqual(response.data['consumer_key_hint'], '…3456')
        self.assertEqual(response.data['account_number'], '01101465587001')
        with connection.cursor() as cursor:
            cursor.execute('SELECT consumer_secret, passkey FROM payments_mpesasettings WHERE id = 1')
            raw_secret, raw_passkey = cursor.fetchone()
        self.assertNotIn('cs-live-secret', raw_secret)
        self.assertNotIn('pk-live-passkey', raw_passkey)
        from .models import MpesaSettings

        self.assertEqual(MpesaSettings.load().consumer_secret, 'cs-live-secret')

    def test_blank_secret_keeps_the_saved_one(self):
        from .models import MpesaSettings

        self._save()
        self.client.patch(self.URL, {'consumer_secret': '', 'shortcode': '600999'}, format='json')
        self.assertEqual(MpesaSettings.load().consumer_secret, 'cs-live-secret')

    def test_bad_values_are_refused(self):
        response = self._save(paybill_number='40-02')
        self.assertEqual(response.status_code, 400)
        self.assertIn('paybill_number', response.data)

    def test_callback_address_is_worked_out_not_typed(self):
        from .models import MpesaSettings

        self._save(callback_url='https://ignored.example/cb/')  # no longer a field
        self.assertEqual(MpesaSettings.load().callback_url, 'https://testserver/api/payments/mpesa/callback/')
        with patch('decouple.config', side_effect=lambda name, default=None, cast=None:
                   'https://api.silverlake.example/api/payments/mpesa/callback/'
                   if name == 'MPESA_CALLBACK_URL' else default):
            self._save()
        self.assertEqual(MpesaSettings.load().callback_url, 'https://api.silverlake.example/api/payments/mpesa/callback/')

    def test_production_needs_an_https_server(self):
        response = self.client.patch(self.URL, self.KEYS, format='json', secure=False)
        self.assertEqual(response.status_code, 400)
        self.assertIn('HTTPS', response.data['environment'])

    def test_cannot_switch_back_on_until_complete(self):
        self.client.patch(self.URL, {'is_enabled': False}, format='json')
        response = self.client.patch(self.URL, {'is_enabled': True}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('is_enabled', response.data)

    def test_saved_keys_take_over_and_prompts_follow_the_switch(self):
        from . import mpesa

        self._save()
        cfg = mpesa.active_config()
        self.assertEqual(cfg.source, 'admin')
        self.assertFalse(mpesa.prompts_configured())  # on by default, but not tested yet
        self._pass_test()
        self.assertTrue(mpesa.prompts_configured())  # live as soon as the test passes
        self.client.patch(self.URL, {'is_enabled': False}, format='json')
        self.assertFalse(mpesa.prompts_configured())  # paused
        self.assertEqual(self.client.patch(self.URL, {'is_enabled': True}, format='json').status_code, 200)
        self.assertTrue(mpesa.prompts_configured())

    def test_changing_keys_pauses_prompts_until_retested(self):
        from . import mpesa

        self._save()
        self._pass_test()
        self.assertTrue(mpesa.prompts_configured())
        response = self.client.patch(self.URL, {'passkey': 'a-new-passkey'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['is_enabled'])
        self.assertFalse(response.data['last_test_ok'])
        self.assertFalse(mpesa.prompts_configured())
        self._pass_test()
        self.assertTrue(mpesa.prompts_configured())
        self.assertEqual(mpesa.payment_destination(), ('400200', '01101465587001'))

    def test_prompt_uses_saved_keys_and_pays_the_bank_account(self):
        from . import mpesa
        from .models import MpesaSettings

        self._save()
        self._pass_test()
        self.client.patch(self.URL, {'is_enabled': True}, format='json')
        with patch('payments.mpesa.get_access_token', return_value='t'), \
                patch('payments.mpesa.requests.post') as mock_post:
            mock_post.return_value.json.return_value = {'CheckoutRequestID': 'ws'}
            mpesa.initiate_stk_push('254712345678', 100, 'SILVERLAKE-1', 'Booking 1')
        url = mock_post.call_args.args[0]
        payload = mock_post.call_args.kwargs['json']
        self.assertTrue(url.startswith('https://api.safaricom.co.ke/'))
        self.assertEqual(payload['BusinessShortCode'], '600999')
        self.assertEqual(payload['PartyB'], '400200')
        self.assertEqual(payload['AccountReference'], '01101465587001')
        self.assertTrue(payload['CallBackURL'].endswith(f'/{MpesaSettings.load().callback_secret}/'))

    def test_callback_with_the_saved_secret_is_accepted(self):
        from .models import MpesaSettings

        self._save()
        driver = Driver.objects.create(full_name='Daraja Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        booking = make_booking(self.super, vehicle, driver=driver, status=BookingStatus.PENDING)
        payment = Payment.objects.create(
            booking=booking, method=PaymentMethod.MPESA, amount=booking.deposit_amount,
            mpesa_checkout_request_id='ws_CO_saved_secret',
        )
        secret = MpesaSettings.load().callback_secret
        self.client.force_authenticate(None)
        bad = self.client.post('/api/payments/mpesa/callback/wrong/', callback_body('ws_CO_saved_secret'), format='json')
        self.assertEqual(bad.status_code, 404)
        ok = self.client.post(f'/api/payments/mpesa/callback/{secret}/', callback_body('ws_CO_saved_secret'), format='json')
        self.assertEqual(ok.status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.SUCCESSFUL)

    def test_test_connection_records_the_result(self):
        self._save()
        with patch('payments.mpesa.get_access_token', return_value='t'):
            ok = self.client.post(f'{self.URL}test-connection/')
        self.assertTrue(ok.data['last_test_ok'])
        with patch('payments.mpesa.get_access_token', side_effect=Exception('401')):
            failed = self.client.post(f'{self.URL}test-connection/')
        self.assertFalse(failed.data['last_test_ok'])
        self.assertIn('refused', failed.data['last_error'])

    def test_test_prompt_sends_kes_1_before_switching_on(self):
        self._save()
        with patch('payments.mpesa.initiate_stk_push', return_value={'CheckoutRequestID': 'ws'}) as mock_stk:
            response = self.client.post(f'{self.URL}test-prompt/', {'phone_number': '0712 345 678'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(mock_stk.call_args.args[:2], ('254712345678', 1))
        self.assertIn('400200', response.data['detail'])

    def test_invoice_page_shows_the_saved_destination(self):
        self._save(paybill_number='247247', account_number='1234567890')
        driver = Driver.objects.create(full_name='Dest Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        booking = make_booking(self.super, vehicle, driver=driver, status=BookingStatus.PENDING)
        from .invoices import create_invoice

        invoice = create_invoice(booking)
        self.client.force_authenticate(None)
        data = self.client.get(f'/api/invoices/{invoice.token}/').data
        self.assertEqual((data['paybill_number'], data['paybill_account']), ('247247', '1234567890'))


class PaymentConfigTests(APITestCase):
    """The public switch the booking and payment pages read before offering Pay with M-Pesa."""

    def test_off_until_daraja_is_set_up_and_switched_on(self):
        data = self.client.get('/api/payment-config/').data
        self.assertFalse(data['mpesa_prompts'])
        self.assertEqual((data['paybill_number'], data['paybill_account']), ('', ''))  # nothing hardcoded

    def test_shows_what_the_admin_entered(self):
        set_company_paybill('247247', '1234567890', 'Equity Bank')
        data = self.client.get('/api/payment-config/').data
        self.assertEqual((data['paybill_number'], data['paybill_account'], data['bank_name']),
                         ('247247', '1234567890', 'Equity Bank'))

    def test_follows_the_admin_switch(self):
        from .models import MpesaSettings

        MpesaSettings.objects.create(
            pk=1, environment='production', shortcode='600999', consumer_key='k', consumer_secret='s',
            passkey='p', callback_url='https://x.example/cb/', pay_to_bank=True, paybill_number='400200',
            account_number='01101465587001', is_enabled=True, last_test_ok=True,
        )
        data = self.client.get('/api/payment-config/').data
        self.assertTrue(data['mpesa_prompts'])
        self.assertNotIn('600999', str(data))  # nothing about the keys leaks


class OwnerDirectPaymentTests(APITestCase):
    """Bookings on a car whose owner (driver-partner or FleetPartner) has set a pay account pay
    that owner directly - prompts, manual details, cash - with no SilverLake payout, and refunds
    owed by the owner. Everything else keeps paying SilverLake."""

    def setUp(self):
        from .models import PayAccount

        self.driver_user = User.objects.create_user(username='owner-driver@example.com', password='pass12345!')
        self.driver = Driver.objects.create(user=self.driver_user, full_name='Owner Driver', is_active=True)
        self.vehicle = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))  # driver-owned
        self.account = PayAccount.objects.create(
            driver=self.driver, kind='bank', paybill_number='247247', account_number='0123456789',
            bank_name='Equity', account_name='Owner Driver',
        )
        self.customer = User.objects.create_user(username='direct-client@example.com', password='pass12345!')

    def _booking(self, vehicle=None, **kwargs):
        return make_booking(self.customer, vehicle or self.vehicle, driver=self.driver, status=BookingStatus.PENDING, **kwargs)

    def test_new_bookings_pay_the_owner_when_they_have_an_account(self):
        self.assertTrue(self._booking().pays_owner_directly)

    def test_no_account_or_company_car_keeps_paying_silverlake(self):
        from .pay_accounts import booking_destination

        self.account.delete()
        booking = self._booking()
        self.assertFalse(booking.pays_owner_directly)
        self.assertFalse(booking_destination(booking).to_owner)
        company_car = make_vehicle(driver=self.driver, is_company_owned=True)
        self.assertFalse(make_booking(self.customer, company_car, driver=self.driver).pays_owner_directly)

    def test_the_flag_never_flips_mid_booking(self):
        booking = self._booking()
        self.account.delete()
        booking.save()
        booking.refresh_from_db()
        self.assertTrue(booking.pays_owner_directly)

    def test_fleet_partner_cars_pay_the_partner(self):
        from .models import PayAccount
        from .pay_accounts import booking_destination

        partner = FleetPartner.objects.create(name='Lakeside Fleet', platform_fee_percent=Decimal('10'))
        PayAccount.objects.create(organization=partner, kind='till', till_number='5551234', account_name='Lakeside')
        car = make_vehicle(owner=partner, is_company_owned=False)
        booking = make_booking(self.customer, car)
        self.assertTrue(booking.pays_owner_directly)
        destination = booking_destination(booking)
        self.assertEqual((destination.kind, destination.till_number, destination.owner_name), ('till', '5551234', 'Lakeside Fleet'))

    @patch('payments.services.mpesa.initiate_stk_push', return_value={'CheckoutRequestID': 'ws_owner'})
    def test_prompt_goes_to_the_owners_account(self, mock_stk):
        booking = self._booking()
        initiate_stk_push_payment(booking, '254712345678', booking.deposit_amount)
        destination = mock_stk.call_args.kwargs['destination']
        self.assertTrue(destination.to_owner)
        self.assertEqual((destination.paybill_number, destination.account_number), ('247247', '0123456789'))

    @patch('payments.services.mpesa.initiate_stk_push', return_value={'CheckoutRequestID': 'ws_platform'})
    def test_silverlake_bookings_send_no_destination(self, mock_stk):
        self.account.delete()
        booking = self._booking()
        initiate_stk_push_payment(booking, '254712345678', booking.deposit_amount)
        self.assertIsNone(mock_stk.call_args.kwargs['destination'])

    def test_phone_number_owners_cannot_be_prompted(self):
        self.account.kind, self.account.phone_number, self.account.paybill_number = 'phone', '254722111222', ''
        self.account.save()
        booking = self._booking()
        with self.assertRaises(PaymentValidationError) as ctx:
            initiate_stk_push_payment(booking, '254712345678', booking.deposit_amount)
        self.assertIn('Send Money to 254722111222', str(ctx.exception))

    def test_till_prompts_use_buy_goods(self):
        from . import mpesa
        from .pay_accounts import Destination

        values = {'MPESA_SHORTCODE': '600999', 'MPESA_PASSKEY': 'k', 'MPESA_CALLBACK_URL': 'https://x.example/cb',
                  'MPESA_CALLBACK_SECRET': 's', 'MPESA_PAY_TO_BANK': True}

        def fake_config(name, default=None, cast=None):
            value = values.get(name, default)
            return cast(value) if cast and value is not None else value

        with patch('payments.mpesa.config', side_effect=fake_config), \
                patch('payments.mpesa.get_access_token', return_value='t'), \
                patch('payments.mpesa.requests.post') as mock_post:
            mock_post.return_value.json.return_value = {'CheckoutRequestID': 'ws'}
            mpesa.initiate_stk_push('254712345678', 100, 'SILVERLAKE-1', 'Booking 1',
                                    destination=Destination(kind='till', till_number='5551234', to_owner=True))
        payload = mock_post.call_args.kwargs['json']
        self.assertEqual(payload['TransactionType'], 'CustomerBuyGoodsOnline')
        self.assertEqual(payload['PartyB'], '5551234')
        self.assertEqual(payload['BusinessShortCode'], '600999')  # sent with the platform's keys

    def test_no_silverlake_payout_when_the_owner_was_paid(self):
        booking = self._booking()
        Payment.objects.create(booking=booking, method=PaymentMethod.MPESA, amount=booking.total_amount,
                               status=PaymentStatus.SUCCESSFUL)
        booking._ensure_driver_payout()
        self.assertFalse(DriverPayout.objects.filter(booking=booking).exists())

    def test_refund_is_the_owners_to_send(self):
        booking = self._booking()
        refund = Refund.objects.create(booking=booking, amount=Decimal('500'))
        self.assertTrue(refund.owed_by_owner)
        with self.assertRaises(PaymentValidationError):
            initiate_refund_disbursement(refund)

    def test_owner_cash_is_never_owed_to_the_silverlake_paybill(self):
        from bookings.serializers import BookingSerializer

        from .services import log_cash_deposit

        booking = self._booking()
        cash = Payment.objects.create(booking=booking, method=PaymentMethod.CASH, amount=booking.deposit_amount,
                                      status=PaymentStatus.SUCCESSFUL, recorded_by_driver=self.driver)
        self.assertFalse(booking.has_undeposited_cash)
        self.assertEqual(BookingSerializer(booking).data['pending_cash_deposits'], [])
        with self.assertRaises(PaymentValidationError):
            log_cash_deposit(cash, cash.amount, 'QGH7ABCDEF', self.driver)

    def test_owner_driver_can_confirm_a_bank_transfer_to_their_own_account(self):
        booking = self._booking()
        transfer = Payment.objects.create(booking=booking, method=PaymentMethod.BANK_TRANSFER,
                                          amount=booking.deposit_amount, note='QGH7ABCDEF')
        self.client.force_authenticate(self.driver_user)
        response = self.client.post(f'/api/driver/payments/{transfer.pk}/confirm/')
        self.assertEqual(response.status_code, 200, response.data)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, PaymentStatus.SUCCESSFUL)

    def test_drivers_still_cannot_confirm_transfers_to_silverlake(self):
        self.account.delete()
        booking = self._booking()
        transfer = Payment.objects.create(booking=booking, method=PaymentMethod.BANK_TRANSFER,
                                          amount=booking.deposit_amount, note='QGH7ABCDEF')
        self.client.force_authenticate(self.driver_user)
        self.assertEqual(self.client.post(f'/api/driver/payments/{transfer.pk}/confirm/').status_code, 400)

    def test_pay_page_shows_the_owners_details(self):
        booking = self._booking()
        data = self.client.get(f'/api/pay/{booking.customer_token}/').data['payment_destination']
        self.assertEqual((data['paybill_number'], data['account_number'], data['owner_name']),
                         ('247247', '0123456789', 'Owner Driver'))
        self.assertTrue(data['to_owner'])


class PayAccountApiTests(APITestCase):
    """Who can see and change where an owner gets paid."""

    def setUp(self):
        self.partner = FleetPartner.objects.create(name='Acme Fleet', platform_fee_percent=Decimal('10'))
        self.org_admin = User.objects.create_superuser(username='acme-admin@example.com', password='x')
        StaffOrganization.objects.create(user=self.org_admin, organization=self.partner)
        self.org_staff = User.objects.create_user(username='acme-staff@example.com', password='x', is_staff=True)
        StaffOrganization.objects.create(user=self.org_staff, organization=self.partner)
        self.platform = User.objects.create_superuser(username='platform-admin@example.com', password='x')
        driver_user = User.objects.create_user(username='payacct-driver@example.com', password='x')
        self.driver = Driver.objects.create(user=driver_user, full_name='Pay Driver', is_active=True)
        self.driver_user = driver_user

    BANK = {'kind': 'bank', 'paybill_number': '400200', 'account_number': '0110 1234 5678', 'bank_name': 'Co-op'}

    def test_org_admin_sets_their_own_organisations_account(self):
        from core.models import AuditLog

        self.client.force_authenticate(self.org_admin)
        response = self.client.put('/api/admin/pay-account/', self.BANK, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['owner_name'], 'Acme Fleet')
        self.assertEqual(response.data['account_number'], '011012345678')
        self.assertTrue(AuditLog.objects.filter(action='pay_account.update').exists())

    def test_org_support_staff_can_view_but_not_change(self):
        self.client.force_authenticate(self.org_staff)
        self.assertEqual(self.client.get('/api/admin/pay-account/').status_code, 200)
        self.assertEqual(self.client.put('/api/admin/pay-account/', self.BANK, format='json').status_code, 403)

    def test_org_admin_cannot_reach_another_owner(self):
        other = FleetPartner.objects.create(name='Other Fleet', platform_fee_percent=Decimal('10'))
        self.client.force_authenticate(self.org_admin)
        response = self.client.put(f'/api/admin/pay-account/?organization={other.pk}', self.BANK, format='json')
        self.assertEqual(response.data['owner_name'], 'Acme Fleet')  # always their own, never `other`

    def test_platform_admin_sets_a_drivers_account(self):
        self.client.force_authenticate(self.platform)
        response = self.client.put(f'/api/admin/pay-account/?driver={self.driver.pk}',
                                   {'kind': 'till', 'till_number': '5551234'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['owner_name'], 'Pay Driver')

    def test_driver_sets_their_own_from_the_portal(self):
        self.client.force_authenticate(self.driver_user)
        response = self.client.put('/api/driver/pay-account/', {'kind': 'phone', 'phone_number': '0722 111 222'},
                                   format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['phone_number'], '254722111222')
        self.assertFalse(response.data['can_prompt'])

    def test_bad_details_are_refused(self):
        self.client.force_authenticate(self.driver_user)
        response = self.client.put('/api/driver/pay-account/', {'kind': 'bank', 'paybill_number': '12'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('paybill_number', response.data)
        self.assertIn('account_number', response.data)


class PlatformFeeInvoiceTests(APITestCase):
    """Monthly platform-fee invoices to owners who are paid directly (payments.platform_fees)."""

    TODAY = timezone.datetime(2026, 12, 1).date()  # the 1st: bills November

    def setUp(self):
        from .models import PayAccount

        self.driver_user = User.objects.create_user(username='fee-driver@example.com', password='x')
        self.driver = Driver.objects.create(user=self.driver_user, full_name='Fee Driver', is_active=True,
                                            email='fee-driver@example.com')
        self.car = make_vehicle(driver=self.driver, price_per_day=Decimal('1000'))
        PayAccount.objects.create(driver=self.driver, kind='till', till_number='5551234')
        self.partner = FleetPartner.objects.create(name='Fee Fleet', platform_fee_percent=Decimal('10'),
                                                   contact_email='fees@feefleet.example.com')
        PayAccount.objects.create(organization=self.partner, kind='paybill', paybill_number='600100')
        self.partner_car = make_vehicle(owner=self.partner, is_company_owned=False, price_per_day=Decimal('2000'))
        self.customer = User.objects.create_user(username='fee-client@example.com', password='x')

    def _trip(self, vehicle, end, status=BookingStatus.COMPLETED, **kwargs):
        start = end - timedelta(days=2)
        booking = make_booking(self.customer, vehicle, driver=self.driver if vehicle == self.car else None,
                               start_date=start, end_date=end, **kwargs)
        Booking = type(booking)
        Booking.objects.filter(pk=booking.pk).update(status=status)
        booking.refresh_from_db()
        return booking

    def test_fee_is_the_owners_percent_of_the_fare_plus_protection(self):
        from .platform_fees import fee_for_booking

        booking = self._trip(self.car, self.TODAY - timedelta(days=5))
        type(booking).objects.filter(pk=booking.pk).update(protection_plan_amount=Decimal('600'))
        booking.refresh_from_db()
        fee = fee_for_booking(booking)
        fare = booking.total_amount - Decimal('600')
        self.assertEqual(fee['fee_percent'], Decimal('15'))
        self.assertEqual(fee['fee_amount'], (fare * Decimal('0.15')).quantize(Decimal('0.01')))
        self.assertEqual(fee['amount'], fee['fee_amount'] + Decimal('600'))
        self.assertEqual(fee_for_booking(self._trip(self.partner_car, self.TODAY - timedelta(days=4)))['fee_percent'],
                         Decimal('10'))

    def test_first_of_the_month_bills_each_owner_once(self):
        from .models import PlatformFeeInvoice
        from .platform_fees import run_monthly_billing

        a = self._trip(self.car, self.TODAY - timedelta(days=10))
        b = self._trip(self.car, self.TODAY - timedelta(days=3))
        self._trip(self.partner_car, self.TODAY - timedelta(days=6))
        self._trip(self.car, self.TODAY - timedelta(days=8), status=BookingStatus.CONFIRMED)  # not completed
        self.assertEqual(run_monthly_billing(self.TODAY + timedelta(days=1)), [])  # only on the 1st
        created = run_monthly_billing(self.TODAY)
        self.assertEqual(len(created), 2)
        driver_invoice = PlatformFeeInvoice.objects.get(driver=self.driver)
        self.assertEqual({line.booking_id for line in driver_invoice.lines.all()}, {a.pk, b.pk})
        self.assertRegex(driver_invoice.number, r'^SL-FEE-202611-\d{4}$')
        self.assertEqual(driver_invoice.due_date, self.TODAY + timedelta(days=14))
        self.assertEqual(run_monthly_billing(self.TODAY), [])  # idempotent
        self.assertEqual({m.to[0] for m in mail.outbox}, {'fee-driver@example.com', 'fees@feefleet.example.com'})

    def test_silverlake_paid_bookings_are_never_billed(self):
        from .models import PayAccount
        from .platform_fees import generate_invoices

        PayAccount.objects.filter(driver=self.driver).delete()
        self._trip(self.car, self.TODAY - timedelta(days=5))  # created without an account: pays SilverLake
        self.assertEqual(generate_invoices(today=self.TODAY), [])

    def test_a_late_trip_goes_on_next_months_invoice(self):
        from .models import PlatformFeeInvoice
        from .platform_fees import generate_invoices

        self._trip(self.car, self.TODAY - timedelta(days=5))
        generate_invoices(today=self.TODAY)
        late = self._trip(self.car, self.TODAY - timedelta(days=4))  # completed after November was billed
        generate_invoices(today=timezone.datetime(2027, 1, 1).date())
        december = PlatformFeeInvoice.objects.get(driver=self.driver, period=timezone.datetime(2026, 12, 1).date())
        self.assertEqual([line.booking_id for line in december.lines.all()], [late.pk])

    @patch('payments.platform_fees.mpesa.prompts_configured', return_value=True)
    @patch('payments.platform_fees.mpesa.initiate_stk_push', return_value={'CheckoutRequestID': 'ws_fee_1'})
    def test_owner_pays_by_prompt_into_silverlakes_account(self, mock_stk, _configured):
        from .platform_fees import apply_callback, generate_invoices

        self._trip(self.car, self.TODAY - timedelta(days=5))
        invoice = generate_invoices(today=self.TODAY)[0]
        self.client.force_authenticate(self.driver_user)
        response = self.client.post(f'/api/driver/platform-fees/{invoice.pk}/pay/', {'phone_number': '0712345678'},
                                    format='json')
        self.assertEqual(response.status_code, 202, response.data)
        self.assertNotIn('destination', mock_stk.call_args.kwargs)  # SilverLake's own account
        self.assertEqual(mock_stk.call_args.args[1], invoice.amount.quantize(Decimal('1')))
        self.assertTrue(apply_callback('ws_fee_1', 0, 'TLK9FEE001'))
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, 'paid')

    @patch('payments.views.config')
    def test_fee_payments_share_the_mpesa_callback(self, mock_config):
        from .models import PlatformFeePayment
        from .platform_fees import generate_invoices

        mock_config.side_effect = lambda key, default='': REAL_SECRET if key == 'MPESA_CALLBACK_SECRET' else default
        self._trip(self.car, self.TODAY - timedelta(days=5))
        invoice = generate_invoices(today=self.TODAY)[0]
        fee_payment = PlatformFeePayment.objects.create(invoice=invoice, method='mpesa', amount=invoice.amount,
                                                        mpesa_checkout_request_id='ws_fee_cb')
        response = self.client.post(f'/api/payments/mpesa/callback/{REAL_SECRET}/', callback_body('ws_fee_cb'),
                                    format='json')
        self.assertEqual(response.status_code, 200)
        fee_payment.refresh_from_db()
        self.assertEqual(fee_payment.status, PaymentStatus.SUCCESSFUL)

    def test_overdue_owners_cars_are_hidden_until_paid_or_kept_listed(self):
        from fleet.models import visible_vehicles

        from .platform_fees import generate_invoices, record_manual_payment

        self._trip(self.car, self.TODAY - timedelta(days=5))
        invoice = generate_invoices(today=self.TODAY)[0]
        # TODAY is a fixed date but "overdue" is checked against the real date, so set the due
        # date relative to now: otherwise this fails once TODAY's 14-day terms have passed.
        type(invoice).objects.filter(pk=invoice.pk).update(due_date=timezone.localdate() + timedelta(days=1))
        self.assertIn(self.car, visible_vehicles())  # not due yet
        type(invoice).objects.filter(pk=invoice.pk).update(due_date=timezone.localdate() - timedelta(days=1))
        self.assertNotIn(self.car, visible_vehicles())
        self.assertIn(self.partner_car, visible_vehicles())  # other owners unaffected
        invoice.refresh_from_db()
        invoice.keep_listed = True
        invoice.save()
        self.assertIn(self.car, visible_vehicles())
        invoice.keep_listed = False
        invoice.save()
        record_manual_payment(invoice, invoice.amount, 'Bank ref 123', None)
        self.assertIn(self.car, visible_vehicles())

    def test_reminders_respect_the_cooldown(self):
        from .platform_fees import generate_invoices, remind_unpaid

        self._trip(self.car, self.TODAY - timedelta(days=5))
        invoice = generate_invoices(today=self.TODAY)[0]
        type(invoice).objects.filter(pk=invoice.pk).update(due_date=timezone.localdate() + timedelta(days=1))
        mail.outbox.clear()
        self.assertEqual(remind_unpaid(), 1)
        self.assertEqual(remind_unpaid(), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_who_sees_and_manages_what(self):
        from .platform_fees import generate_invoices

        self._trip(self.car, self.TODAY - timedelta(days=5))
        self._trip(self.partner_car, self.TODAY - timedelta(days=5))
        generate_invoices(today=self.TODAY)
        org_admin = User.objects.create_superuser(username='fee-org@example.com', password='x')
        StaffOrganization.objects.create(user=org_admin, organization=self.partner)
        self.client.force_authenticate(org_admin)
        rows = self.client.get('/api/admin/platform-fees/').data
        self.assertEqual([r['owner_name'] for r in rows], ['Fee Fleet'])
        self.assertEqual(self.client.post('/api/admin/platform-fees/generate/').status_code, 403)
        self.assertEqual(self.client.post(f"/api/admin/platform-fees/{rows[0]['id']}/cancel/").status_code, 403)
        platform = User.objects.create_superuser(username='fee-platform@example.com', password='x')
        self.client.force_authenticate(platform)
        self.assertEqual(len(self.client.get('/api/admin/platform-fees/').data), 2)
        paid = self.client.post(f"/api/admin/platform-fees/{rows[0]['id']}/record-payment/",
                                {'amount': rows[0]['amount'], 'reference': 'EFT 991'}, format='json')
        self.assertEqual(paid.data['status'], 'paid')
        self.client.force_authenticate(self.driver_user)
        self.assertEqual([r['owner_name'] for r in self.client.get('/api/driver/platform-fees/').data], ['Fee Driver'])



class StkStatusCheckTests(APITestCase):
    """A prompt whose callback never arrives is checked with Safaricom (mpesa.query_stk_status)
    instead of being assumed failed - the Rentipay behaviour."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Query Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        self.customer = User.objects.create_user(username='query-client@example.com', password='pass12345!')
        self.booking = make_booking(self.customer, vehicle, driver=driver, status=BookingStatus.PENDING)

    def _pending(self, minutes_old, checkout='ws_CO_query'):
        payment = Payment.objects.create(booking=self.booking, method=PaymentMethod.MPESA,
                                         amount=self.booking.deposit_amount, mpesa_checkout_request_id=checkout)
        Payment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_old))
        payment.refresh_from_db()
        return payment

    @patch('payments.services.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.query_stk_status', return_value='paid')
    def test_a_lost_callback_still_ends_up_paid(self, mock_query, _configured):
        from .services import expire_stale_mpesa_payments

        payment = self._pending(minutes_old=10)
        self.assertEqual(expire_stale_mpesa_payments(), 0)
        payment.refresh_from_db()
        self.booking.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.SUCCESSFUL)
        self.assertEqual(self.booking.status, BookingStatus.CONFIRMED)
        mock_query.assert_called_once_with('ws_CO_query')

    @patch('payments.services.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.query_stk_status', return_value='pending')
    def test_still_processing_waits_then_gives_up_after_a_day(self, _query, _configured):
        from .services import expire_stale_mpesa_payments

        recent = self._pending(minutes_old=10)
        old = self._pending(minutes_old=25 * 60, checkout='ws_CO_old')
        self.assertEqual(expire_stale_mpesa_payments(), 1)
        recent.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual(recent.status, PaymentStatus.PENDING)
        self.assertEqual(old.status, PaymentStatus.FAILED)

    @patch('payments.services.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.query_stk_status', return_value='failed')
    def test_cancelled_prompts_are_marked_failed(self, _query, _configured):
        from .services import expire_stale_mpesa_payments

        payment = self._pending(minutes_old=10)
        expire_stale_mpesa_payments()
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.FAILED)

    @patch('payments.services.mpesa.prompts_configured', return_value=True)
    @patch('payments.services.mpesa.query_stk_status', return_value='paid')
    def test_the_polling_page_asks_safaricom_too(self, mock_query, _configured):
        from django.core.cache import cache

        cache.clear()
        payment = self._pending(minutes_old=1)
        response = self.client.get(f'/api/pay/{self.booking.customer_token}/payments/{payment.pk}/')
        self.assertEqual(response.data['status'], PaymentStatus.SUCCESSFUL)
        mock_query.assert_called_once()

    def test_without_daraja_it_falls_back_to_the_old_timeout(self):
        from .services import expire_stale_mpesa_payments

        payment = self._pending(minutes_old=10)
        self.assertEqual(expire_stale_mpesa_payments(), 1)
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.FAILED)

    def test_query_reads_safaricoms_answers(self):
        from . import mpesa

        cfg = mpesa.DarajaConfig(source='admin', environment='sandbox', consumer_key='k', consumer_secret='s',
                                 shortcode='174379', passkey='p', callback_url='https://x.example/cb',
                                 callback_secret='z', pay_to_bank=False, paybill_number='', account_number='')

        def answer(status_code, body):
            response = type('R', (), {'status_code': status_code, 'json': lambda self: body, 'text': ''})()
            return patch('payments.mpesa.requests.post', return_value=response)

        with patch('payments.mpesa.get_access_token', return_value='t'):
            with answer(200, {'ResponseCode': '0', 'ResultCode': '0'}):
                self.assertEqual(mpesa.query_stk_status('ws', cfg), 'paid')
            with answer(200, {'ResponseCode': '0', 'ResultCode': '1032', 'ResultDesc': 'Request cancelled by user'}):
                self.assertEqual(mpesa.query_stk_status('ws', cfg), 'failed')
            with answer(200, {'ResponseCode': '0', 'ResultCode': '4999',
                              'ResultDesc': 'The transaction is still under processing'}):
                self.assertEqual(mpesa.query_stk_status('ws', cfg), 'pending')
            with answer(500, {'errorCode': '500.001.1001', 'errorMessage': 'The transaction is being processed'}):
                self.assertEqual(mpesa.query_stk_status('ws', cfg), 'pending')
            with answer(400, {'errorCode': '400.002.02', 'errorMessage': 'Bad Request'}):
                with self.assertRaises(mpesa.StkQueryError):
                    mpesa.query_stk_status('ws', cfg)



class FeePaymentStatusCheckTests(APITestCase):
    """Owners' fee prompts get the same "ask Safaricom when the callback is late" treatment."""

    def setUp(self):
        partner = FleetPartner.objects.create(name='Check Fleet', platform_fee_percent=Decimal('10'))
        from .models import PlatformFeeInvoice

        self.invoice = PlatformFeeInvoice.objects.create(organization=partner, period=timezone.localdate().replace(day=1),
                                                         amount=Decimal('500'), due_date=timezone.localdate())

    def _pending(self, minutes_old):
        from .models import PlatformFeePayment

        payment = PlatformFeePayment.objects.create(invoice=self.invoice, method='mpesa', amount=Decimal('500'),
                                                    mpesa_checkout_request_id='ws_fee_q')
        PlatformFeePayment.objects.filter(pk=payment.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_old))
        return payment

    @patch('payments.platform_fees.mpesa.prompts_configured', return_value=True)
    @patch('payments.platform_fees.mpesa.query_stk_status', return_value='paid')
    def test_sweep_marks_a_late_fee_payment_paid(self, _query, _configured):
        from .platform_fees import check_pending_fee_payments

        payment = self._pending(minutes_old=10)
        check_pending_fee_payments()
        payment.refresh_from_db()
        self.invoice.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.SUCCESSFUL)
        self.assertEqual(self.invoice.status, 'paid')

    @patch('payments.platform_fees.mpesa.prompts_configured', return_value=True)
    @patch('payments.platform_fees.mpesa.query_stk_status', return_value='pending')
    def test_gives_up_after_a_day(self, _query, _configured):
        from .platform_fees import check_pending_fee_payments

        payment = self._pending(minutes_old=25 * 60)
        check_pending_fee_payments()
        payment.refresh_from_db()
        self.assertEqual(payment.status, PaymentStatus.FAILED)


class PayPageConvenienceTests(APITestCase):
    """The no-login pay page can prompt the booking's own phone (shown masked), and the status
    the page polls carries the M-Pesa receipt for the success screen."""

    def setUp(self):
        driver = Driver.objects.create(full_name='Pay Page Driver', is_active=True)
        vehicle = make_vehicle(driver=driver, price_per_day=Decimal('1000'))
        customer = User.objects.create_user(username='paypage@example.com', password='pass12345!')
        self.booking = make_booking(customer, vehicle, driver=driver, status=BookingStatus.PENDING,
                                    customer_phone='254712345678')

    def test_page_shows_the_booking_phone_masked(self):
        data = self.client.get(f'/api/pay/{self.booking.customer_token}/').data
        self.assertEqual(data['phone_masked'], '0712 ••• 678')
        self.assertNotIn('254712345678', str(data))

    @patch('payments.services.mpesa.initiate_stk_push', return_value={'CheckoutRequestID': 'ws_pp'})
    def test_blank_phone_prompts_the_booking_phone(self, mock_stk):
        response = self.client.post(f'/api/pay/{self.booking.customer_token}/stk-push/',
                                    {'amount': str(self.booking.deposit_amount)}, format='json')
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(mock_stk.call_args.kwargs['phone_number'], '254712345678')

    def test_status_carries_the_receipt(self):
        payment = Payment.objects.create(booking=self.booking, method=PaymentMethod.MPESA, amount=Decimal('1'),
                                         status=PaymentStatus.SUCCESSFUL, mpesa_receipt_number='TLK9RCPT01')
        data = self.client.get(f'/api/pay/{self.booking.customer_token}/payments/{payment.pk}/').data
        self.assertEqual((data['status'], data['receipt']), ('successful', 'TLK9RCPT01'))


# KRA eTIMS tests live in their own file; imported here so `manage.py test payments.tests` (what
# CI runs) picks them up.
from .tests_etims import EtimsAdminApiTests, EtimsQueueAndSendTests  # noqa: E402,F401
