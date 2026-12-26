"""KRA eTIMS (payments.etims, payments.etims_views). Imported by payments/tests.py so CI's
`manage.py test payments.tests` runs these too. KRA is never called: requests.post is mocked."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APITestCase

from bookings.tests import make_booking, make_vehicle
from core.models import CorporateAccount
from fleet.models import FleetPartner

from . import etims
from .models import (
    EtimsInvoice,
    EtimsSettings,
    PayAccount,
    Payment,
    PaymentMethod,
    PaymentStatus,
    PlatformFeeInvoice,
    PlatformFeePayment,
    Refund,
    RefundStatus,
)

User = get_user_model()
OK_SALE = {'curRcptNo ': '7', 'totRcptNo ': '19', 'intrlData': 'EAHSAV6ECUUXSY6PCCJYAUP6MI',
           'rcptSign': 'QUII27MATATSHFRB', 'sdcDateTime': '20261226101500'}


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body, self.status_code = body, status_code

    def json(self):
        return self.body


def kra(result='000', data=None, message='It is succeeded'):
    return FakeResponse({'resultCd': result, 'resultMsg': message, 'resultDt': '20261226101500', 'data': data})


def live_settings(**overrides):
    fields = dict(
        environment='sandbox', kra_pin='P051234567X', branch_id='00', device_serial='SLK-OSCU-01', tax_type='B',
        cmc_key='secret-cmc-key', sdc_id='KRACU0100000001', mrc_no='WIS01000150', initialized_at=timezone.now(),
        items_registered=True, is_enabled=True, live_since=timezone.now() - timedelta(hours=1),
    )
    fields.update(overrides)
    row = EtimsSettings.load()
    for key, value in fields.items():
        setattr(row, key, value)
    row.save()
    return row


class EtimsTestData:
    def make_data(self):
        self.customer = User.objects.create_user(username='etims-client@example.com', password='x')
        self.company_car = make_vehicle(name='Toyota Prado', price_per_day=Decimal('5800'))
        self.partner = FleetPartner.objects.create(name='Lakeside Fleet', kra_pin='P000111222Q')
        PayAccount.objects.create(organization=self.partner, kind='paybill', paybill_number='600100')
        self.partner_car = make_vehicle(name='Partner Car', owner=self.partner, is_company_owned=False)

    def paid_booking(self, vehicle=None, amount=None, method=PaymentMethod.MPESA, **kwargs):
        booking = make_booking(self.customer, vehicle or self.company_car, **kwargs)
        Payment.objects.create(booking=booking, method=method, status=PaymentStatus.SUCCESSFUL,
                               amount=booking.total_amount if amount is None else amount)
        return booking


class EtimsQueueAndSendTests(EtimsTestData, TestCase):
    def setUp(self):
        self.make_data()
        self.row = live_settings()

    def test_tax_is_inside_the_price(self):
        self.assertEqual(etims.tax_included(Decimal('11600'), 16), Decimal('1600.00'))
        self.assertEqual(etims.tax_included(Decimal('1000'), 0), Decimal('0.00'))

    def test_only_fully_paid_sales_silverlake_collects_are_queued(self):
        mine = self.paid_booking()
        partly = self.paid_booking(amount=Decimal('100'))
        owners = self.paid_booking(vehicle=self.partner_car)
        self.assertTrue(owners.pays_owner_directly)
        self.assertEqual(etims.queue_due_invoices(self.row), 1)
        inv = EtimsInvoice.objects.get()
        self.assertEqual((inv.booking, inv.kind, inv.invoice_no, inv.amount), (mine, 'booking', 1, mine.total_amount))
        self.assertFalse(EtimsInvoice.objects.filter(booking__in=[partly, owners]).exists())
        self.assertEqual(etims.queue_due_invoices(self.row), 0)  # never twice

    def test_sales_paid_before_going_live_are_never_reported(self):
        self.paid_booking()
        Payment.objects.update(updated_at=self.row.live_since - timedelta(minutes=5))
        self.assertEqual(etims.queue_due_invoices(self.row), 0)

    def test_nothing_happens_until_switched_on(self):
        self.paid_booking()
        live_settings(is_enabled=False)
        with patch('payments.etims.requests.post') as post:
            self.assertEqual(etims.run_sweep(), 0)
        post.assert_not_called()
        self.assertFalse(EtimsInvoice.objects.exists())

    def test_a_sent_sale_keeps_kras_receipt_details(self):
        booking = self.paid_booking()
        with patch('payments.etims.requests.post', return_value=kra(data=OK_SALE)) as post:
            self.assertEqual(etims.run_sweep(), 1)
        url, body, headers = post.call_args.args[0], post.call_args.kwargs['json'], post.call_args.kwargs['headers']
        self.assertTrue(url.endswith('/etims-api/saveTrnsSalesOsdc'))
        self.assertEqual(headers['cmcKey'], 'secret-cmc-key')
        self.assertEqual((body['tin'], body['bhfId'], body['invcNo'], body['orgInvcNo']), ('P051234567X', '00', 1, 0))
        self.assertEqual((body['rcptTyCd'], body['pmtTyCd'], body['trdInvcNo']), ('S', '06', booking.reference))
        total = float(booking.total_amount)
        self.assertEqual((body['totAmt'], body['taxblAmtB'], body['taxblAmtA']), (total, total, 0))
        self.assertEqual(body['taxAmtB'], float(etims.tax_included(booking.total_amount, 16)))
        self.assertEqual(body['custNm'], 'Jane Doe')
        line = body['itemList'][0]
        self.assertEqual((line['itemCd'], line['taxTyCd'], line['totAmt']), ('KE3NTU0000001', 'B', total))
        self.assertIn('Toyota Prado', line['itemNm'])

        inv = EtimsInvoice.objects.get()
        self.assertEqual(inv.status, 'sent')
        self.assertEqual((inv.receipt_no, inv.control_unit_invoice_no), ('7', 'KRACU0100000001/7'))
        self.assertEqual(inv.signature_display, 'QUII-27MA-TATS-HFRB')
        self.assertIn('Data=P051234567X00QUII27MATATSHFRB', inv.verify_url)

    def test_discounts_and_protection_plan_become_their_own_lines(self):
        from bookings.models import ProtectionPlan

        plan = ProtectionPlan.objects.create(name='Full cover', price_per_day=Decimal('500'))
        booking = make_booking(self.customer, self.company_car, service_type='self_drive', protection_plan=plan)
        type(booking).objects.filter(pk=booking.pk).update(discount_amount=Decimal('300'))
        booking.refresh_from_db()
        lines = etims.booking_lines(booking)
        self.assertEqual([line.item for line in lines], ['hire', 'protection'])
        self.assertEqual(lines[0].discount, Decimal('300.00'))
        self.assertEqual(sum(line.total for line in lines), booking.total_amount)

    def test_corporate_buyers_pin_goes_on_the_invoice(self):
        company = CorporateAccount.objects.create(name='Lake Basin Authority', kra_pin='P051999888Z')
        self.paid_booking(corporate_account=company, method=PaymentMethod.INVOICE)
        etims.queue_due_invoices(self.row)
        body, _, _ = etims.build_sale(self.row, EtimsInvoice.objects.get())
        self.assertEqual((body['custTin'], body['custNm'], body['pmtTyCd']), ('P051999888Z', 'Lake Basin Authority', '02'))

    def test_a_failed_send_is_retried_later_with_the_same_number(self):
        self.paid_booking()
        with patch('payments.etims.requests.post', return_value=kra('999', message='unknown error')):
            etims.run_sweep()
        inv = EtimsInvoice.objects.get()
        self.assertEqual((inv.status, inv.attempts, inv.invoice_no), ('failed', 1, 1))
        self.assertIn('999', inv.last_error)
        self.assertGreater(inv.next_attempt_at, timezone.now())
        with patch('payments.etims.requests.post') as post:
            etims.run_sweep()  # not due yet
        post.assert_not_called()
        EtimsInvoice.objects.update(next_attempt_at=timezone.now())
        with patch('payments.etims.requests.post', return_value=kra(data=OK_SALE)):
            etims.run_sweep()
        inv.refresh_from_db()
        self.assertEqual((inv.status, inv.invoice_no, inv.attempts), ('sent', 1, 2))

    def test_falls_back_to_the_api_address_without_etims_api_on_404(self):
        etims._working_base.clear()
        self.paid_booking()
        with patch('payments.etims.requests.post', side_effect=[FakeResponse({}, 404), kra(data=OK_SALE)]) as post:
            etims.run_sweep()
        urls = [c.args[0] for c in post.call_args_list]
        self.assertEqual(urls, ['https://etims-api-sbx.kra.go.ke/etims-api/saveTrnsSalesOsdc',
                                'https://etims-api-sbx.kra.go.ke/saveTrnsSalesOsdc'])
        self.assertEqual(EtimsInvoice.objects.get().status, 'sent')
        self.assertEqual(etims._working_base['sandbox'], 'https://etims-api-sbx.kra.go.ke')
        etims._working_base.clear()

    def test_kra_down_does_not_raise(self):
        import requests

        self.paid_booking()
        with patch('payments.etims.requests.post', side_effect=requests.ConnectionError('down')):
            etims.run_sweep()
        self.assertEqual(EtimsInvoice.objects.get().status, 'failed')

    def test_an_invoice_kra_already_has_waits_for_an_admin(self):
        self.paid_booking()
        with patch('payments.etims.requests.post', return_value=kra('994', message='There is an overlapped Data')):
            etims.run_sweep()
        inv = EtimsInvoice.objects.get()
        self.assertEqual(inv.status, 'needs_review')
        self.assertIn('already has invoice number 1', inv.last_error)

    def test_gives_up_to_an_admin_after_max_attempts(self):
        self.paid_booking()
        etims.queue_due_invoices(self.row)
        EtimsInvoice.objects.update(attempts=etims.MAX_ATTEMPTS - 1)
        with patch('payments.etims.requests.post', return_value=kra('999')):
            etims.send_pending(self.row)
        self.assertEqual(EtimsInvoice.objects.get().status, 'needs_review')

    def test_a_refund_sends_a_credit_note_against_the_sale(self):
        booking = self.paid_booking()
        with patch('payments.etims.requests.post', return_value=kra(data=OK_SALE)):
            etims.run_sweep()
        Refund.objects.create(booking=booking, amount=Decimal('2000'), status=RefundStatus.ISSUED, issued_at=timezone.now())
        with patch('payments.etims.requests.post', return_value=kra(data=OK_SALE)) as post:
            etims.run_sweep()
        body = post.call_args.kwargs['json']
        self.assertEqual((body['rcptTyCd'], body['orgInvcNo'], body['invcNo'], body['rfdRsnCd']), ('R', 1, 2, '06'))
        self.assertEqual((body['totAmt'], body['trdInvcNo']), (2000.0, f'{booking.reference}-R'))
        credit = EtimsInvoice.objects.get(kind='credit_note')
        self.assertEqual((credit.original.booking, credit.status), (booking, 'sent'))

    def test_a_paid_platform_fee_is_reported_to_the_owner(self):
        fee = PlatformFeeInvoice.objects.create(organization=self.partner, period=timezone.localdate().replace(day=1),
                                                amount=Decimal('4500'), due_date=timezone.localdate())
        PlatformFeePayment.objects.create(invoice=fee, method='mpesa', amount=Decimal('4500'), status='successful')
        etims.queue_due_invoices(self.row)
        inv = EtimsInvoice.objects.get()
        body, _, _ = etims.build_sale(self.row, inv)
        self.assertEqual((inv.kind, body['custTin'], body['custNm'], body['trdInvcNo']),
                         ('platform_fee', 'P000111222Q', 'Lakeside Fleet', fee.number))
        self.assertEqual(body['itemList'][0]['itemCd'], 'KE3NTU0000003')

    def test_numbers_are_separate_per_environment(self):
        self.paid_booking()
        etims.queue_due_invoices(self.row)
        prod = live_settings(environment='production')
        self.paid_booking()
        Payment.objects.update(updated_at=timezone.now())
        etims.queue_due_invoices(prod)
        self.assertEqual(
            sorted(EtimsInvoice.objects.values_list('environment', 'invoice_no')),
            [('production', 1), ('production', 2), ('sandbox', 1)],
        )

    def test_receipt_pdf_prints_the_kra_details(self):
        from bookings.receipts import generate_receipt_pdf

        booking = self.paid_booking()
        with patch('payments.etims.requests.post', return_value=kra(data=OK_SALE)):
            etims.run_sweep()
        with patch('bookings.receipts.pisa.CreatePDF') as create:
            generate_receipt_pdf(booking)
        html = create.call_args.args[0]
        self.assertIn('KRA eTIMS Tax Invoice', html)
        self.assertIn('KRACU0100000001/7', html)
        self.assertIn('QUII-27MA-TATS-HFRB', html)
        self.assertIn('data:image/png;base64,', html)

    def test_receipt_has_no_kra_block_before_it_is_sent(self):
        from bookings.receipts import generate_receipt_pdf

        booking = self.paid_booking()
        with patch('bookings.receipts.pisa.CreatePDF') as create:
            generate_receipt_pdf(booking)
        self.assertNotIn('KRA eTIMS Tax Invoice', create.call_args.args[0])


class EtimsAdminApiTests(EtimsTestData, APITestCase):
    URL = '/api/admin/etims/'

    def setUp(self):
        self.make_data()
        self.admin = User.objects.create_superuser(username='etims-super@example.com', password='pass12345!')
        self.client.force_authenticate(self.admin)

    def test_only_platform_superadmins(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(self.URL).status_code, 403)

    def test_save_validates_the_details(self):
        response = self.client.patch(self.URL, {'kra_pin': 'P05', 'branch_id': '1', 'tax_type': 'Z'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data), {'kra_pin', 'branch_id', 'tax_type'})
        response = self.client.patch(self.URL, {'kra_pin': 'p051234567x', 'device_serial': 'SLK-OSCU-01'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['kra_pin'], 'P051234567X')

    def test_initialize_stores_the_key_without_ever_showing_it(self):
        self.client.patch(self.URL, {'kra_pin': 'P051234567X', 'device_serial': 'SLK-OSCU-01'}, format='json')
        init = {'info': {'tin': 'P051234567X', 'sdcId': 'KRACU0100000001', 'mrcNo': 'WIS01000150',
                         'cmcKey': 'f0b9831bd2334874b7ec815e40347bc4'}}
        with patch('payments.etims.requests.post', side_effect=[kra(data=init)] + [kra()] * 3) as post:
            response = self.client.post(self.URL + 'initialize/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn('f0b9831bd2334874b7ec815e40347bc4', str(response.data))
        self.assertEqual(post.call_args_list[0].kwargs['json'], {'tin': 'P051234567X', 'bhfId': '00', 'dvcSrlNo': 'SLK-OSCU-01'})
        self.assertEqual([c.args[0].rsplit('/', 1)[1] for c in post.call_args_list[1:]], ['saveItem'] * 3)
        row = EtimsSettings.load()
        self.assertEqual((row.cmc_key, row.sdc_id, row.items_registered), ('f0b9831bd2334874b7ec815e40347bc4',
                                                                           'KRACU0100000001', True))
        raw = EtimsSettings.objects.filter(pk=1).values_list('cmc_key', flat=True).query
        from django.db import connection

        with connection.cursor() as cursor:
            cursor.execute(*raw.sql_with_params())
            self.assertNotIn('f0b9831bd2334874b7ec815e40347bc4', cursor.fetchone()[0])  # encrypted at rest

    def test_initialize_explains_an_already_installed_device(self):
        self.client.patch(self.URL, {'kra_pin': 'P051234567X', 'device_serial': 'SLK-OSCU-01'}, format='json')
        with patch('payments.etims.requests.post', return_value=kra('902', message='This device is installed')):
            response = self.client.post(self.URL + 'initialize/')
        self.assertEqual(response.status_code, 502)
        self.assertIn('already initialized', response.data['detail'])

    def test_switching_on_needs_initialization_and_starts_from_now(self):
        self.assertEqual(self.client.patch(self.URL, {'is_enabled': True}, format='json').status_code, 400)
        live_settings(is_enabled=False, live_since=None)
        response = self.client.patch(self.URL, {'is_enabled': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['sending'])
        self.assertAlmostEqual(EtimsSettings.load().live_since, timezone.now(), delta=timedelta(seconds=10))

    def test_changing_the_device_after_initialization_needs_confirming(self):
        live_settings()
        response = self.client.patch(self.URL, {'device_serial': 'OTHER'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('device', response.data)
        response = self.client.patch(self.URL, {'device_serial': 'OTHER', 'reset_device': True}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['is_initialized'])
        self.assertFalse(response.data['is_enabled'])
        self.assertEqual(EtimsSettings.load().cmc_key, '')

    def test_changing_the_tax_type_registers_the_items_again(self):
        live_settings()
        with patch('payments.etims.requests.post', return_value=kra()) as post:
            response = self.client.patch(self.URL, {'tax_type': 'D'}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual({c.kwargs['json']['taxTyCd'] for c in post.call_args_list}, {'D'})
        self.assertTrue(response.data['sending'])

    def test_list_retry_and_mark_checked(self):
        row = live_settings()
        TestData = EtimsTestData()
        TestData.customer, TestData.company_car = self.customer, self.company_car
        TestData.paid_booking()
        etims.queue_due_invoices(row)
        inv = EtimsInvoice.objects.get()
        EtimsInvoice.objects.update(status='needs_review', attempts=8, last_error='KRA already has it')
        listed = self.client.get(self.URL + 'invoices/?status=needs_review').data['results']
        self.assertEqual([i['id'] for i in listed], [inv.id])
        self.assertEqual(self.client.post(f'{self.URL}invoices/{inv.id}/retry/').data['status'], 'pending')
        inv.refresh_from_db()
        self.assertEqual(inv.attempts, 0)
        response = self.client.post(f'{self.URL}invoices/{inv.id}/mark_checked/')
        self.assertEqual(response.data['status'], 'sent')
        self.assertEqual(self.client.post(f'{self.URL}invoices/{inv.id}/retry/').status_code, 400)
