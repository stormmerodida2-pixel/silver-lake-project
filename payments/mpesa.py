"""
Safaricom Daraja API client for M-Pesa STK Push and B2C payouts.

STK Push (customer-facing) requires these env vars (see .env.example) once you have Daraja app
credentials: MPESA_CONSUMER_KEY, MPESA_CONSUMER_SECRET, MPESA_SHORTCODE, MPESA_PASSKEY,
MPESA_CALLBACK_URL, MPESA_CALLBACK_SECRET
Sandbox docs: https://developer.safaricom.co.ke/APIs/MpesaExpressSimulate

B2C (paying drivers/FleetPartners out - see payments.services.initiate_payout_disbursement) is a
separate Daraja product with its own "Go Live" application and credentials: MPESA_B2C_SHORTCODE,
MPESA_B2C_INITIATOR_NAME, MPESA_B2C_SECURITY_CREDENTIAL, MPESA_B2C_CALLBACK_URL. Entirely optional
- leave unset and payouts just stay on the existing manual Mark Paid flow.
Sandbox docs: https://developer.safaricom.co.ke/APIs/BusinessToCustomer
"""
import base64
import re
from datetime import datetime

import requests
from decouple import config
from django.conf import settings

MPESA_ENV = config('MPESA_ENV', default='sandbox')
BASE_URL = 'https://sandbox.safaricom.co.ke' if MPESA_ENV == 'sandbox' else 'https://api.safaricom.co.ke'


# The fields STK Push can't run without - see prompts_configured().
_STK_SETTINGS = (
    'MPESA_CONSUMER_KEY', 'MPESA_CONSUMER_SECRET', 'MPESA_SHORTCODE', 'MPESA_PASSKEY',
    'MPESA_CALLBACK_URL', 'MPESA_CALLBACK_SECRET',
)


def prompts_configured():
    """Whether an M-Pesa PIN prompt can be sent at all - every Daraja STK setting is present.
    Pages use this to offer Pay now only when it can actually work, instead of a button that
    always fails until the client's Daraja keys arrive."""
    return all(config(name, default='').strip() for name in _STK_SETTINGS)


def pays_to_bank():
    """True when prompts pay straight into the company's bank account through its bank's Paybill
    (PartyB = COMPANY_PAYBILL_NUMBER, AccountReference = COMPANY_PAYBILL_ACCOUNT) rather than into
    MPESA_SHORTCODE itself - the same routing Rentipay uses for landlords paid into a bank
    (tested live there: "Ksh1.00 sent to Absa Bank Kenya PLC for account ..."). The Daraja keys
    can belong to any STK-enabled shortcode; the money never lands on it."""
    return config('MPESA_PAY_TO_BANK', default=False, cast=bool)


def _transaction_desc(text):
    """Safaricom's TransactionDesc: up to 13 letters, digits and spaces."""
    cleaned = ' '.join(re.sub(r'[^A-Za-z0-9 ]', '', text or '').split())
    return cleaned[:13] or 'SilverLake'


def get_access_token():
    consumer_key = config('MPESA_CONSUMER_KEY')
    consumer_secret = config('MPESA_CONSUMER_SECRET')
    response = requests.get(
        f'{BASE_URL}/oauth/v1/generate?grant_type=client_credentials',
        auth=(consumer_key, consumer_secret),
        timeout=15,
    )
    response.raise_for_status()
    return response.json()['access_token']


def initiate_stk_push(phone_number, amount, account_reference, transaction_desc):
    shortcode = config('MPESA_SHORTCODE')
    passkey = config('MPESA_PASSKEY')
    # The secret is appended here rather than baked into MPESA_CALLBACK_URL directly, since
    # .env files don't support variable interpolation - this keeps the two independently
    # configurable while still landing on the same secret-guarded callback path.
    callback_secret = config('MPESA_CALLBACK_SECRET', default='')
    callback_url = f"{config('MPESA_CALLBACK_URL').rstrip('/')}/{callback_secret}/"

    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    password = base64.b64encode(f'{shortcode}{passkey}{timestamp}'.encode()).decode()

    party_b = shortcode
    if pays_to_bank():
        # Straight to the bank account: the bank's Paybill as the recipient, the account number
        # as the reference (that's what the bank credits it by). Payments are matched back to
        # the booking by CheckoutRequestID in the callback, never by this reference.
        party_b = settings.COMPANY_PAYBILL_NUMBER
        account_reference = settings.COMPANY_PAYBILL_ACCOUNT

    payload = {
        'BusinessShortCode': shortcode,
        'Password': password,
        'Timestamp': timestamp,
        'TransactionType': 'CustomerPayBillOnline',
        'Amount': int(amount),
        'PartyA': phone_number,
        'PartyB': party_b,
        'PhoneNumber': phone_number,
        'CallBackURL': callback_url,
        'AccountReference': account_reference,
        'TransactionDesc': _transaction_desc(transaction_desc),
    }

    response = requests.post(
        f'{BASE_URL}/mpesa/stkpush/v1/processrequest',
        json=payload,
        headers={'Authorization': f'Bearer {get_access_token()}'},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


def initiate_b2c_payment(phone_number, amount, remarks, occasion=''):
    """Business-to-Customer disbursement - SilverLake paying a driver/FleetPartner their share of
    a booking straight to their M-Pesa number, instead of a staff member wiring it by hand and
    clicking Mark Paid. Raises decouple.UndefinedValueError if the B2C-specific env vars below
    aren't set - callers (payments.services.initiate_payout_disbursement) turn that into a
    friendly "not configured yet, use Mark Paid instead" message rather than a raw 500."""
    shortcode = config('MPESA_B2C_SHORTCODE')
    initiator_name = config('MPESA_B2C_INITIATOR_NAME')
    security_credential = config('MPESA_B2C_SECURITY_CREDENTIAL')
    callback_secret = config('MPESA_CALLBACK_SECRET', default='')
    result_url = f"{config('MPESA_B2C_CALLBACK_URL').rstrip('/')}/{callback_secret}/"

    payload = {
        'InitiatorName': initiator_name,
        'SecurityCredential': security_credential,
        'CommandID': 'BusinessPayment',
        'Amount': int(amount),
        'PartyA': shortcode,
        'PartyB': phone_number,
        'Remarks': remarks[:100],
        # Safaricom requires both, even though this project treats a timeout the same as any
        # other failure (see payments.views.mpesa_b2c_result) - one handler serves both.
        'QueueTimeOutURL': result_url,
        'ResultURL': result_url,
        'Occasion': occasion[:100],
    }

    response = requests.post(
        f'{BASE_URL}/mpesa/b2c/v1/paymentrequest',
        json=payload,
        headers={'Authorization': f'Bearer {get_access_token()}'},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()
