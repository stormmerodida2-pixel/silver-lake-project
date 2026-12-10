"""
Safaricom Daraja API client for M-Pesa STK Push and B2C payouts.

STK Push (customer-facing) runs on whichever Daraja connection is active (see active_config):
the keys a platform superadmin saved in Admin > M-Pesa (Daraja) (payments.models.MpesaSettings)
once they're complete, otherwise these env vars (see .env.example): MPESA_CONSUMER_KEY,
MPESA_CONSUMER_SECRET, MPESA_SHORTCODE, MPESA_PASSKEY, MPESA_CALLBACK_URL, MPESA_CALLBACK_SECRET,
MPESA_ENV, MPESA_PAY_TO_BANK.
Sandbox docs: https://developer.safaricom.co.ke/APIs/MpesaExpressSimulate

B2C (paying drivers/FleetPartners out - see payments.services.initiate_payout_disbursement) is a
separate Daraja product with its own "Go Live" application and credentials, still env-only:
MPESA_B2C_SHORTCODE, MPESA_B2C_INITIATOR_NAME, MPESA_B2C_SECURITY_CREDENTIAL,
MPESA_B2C_CALLBACK_URL. Entirely optional - leave unset and payouts just stay on the existing
manual Mark Paid flow.
Sandbox docs: https://developer.safaricom.co.ke/APIs/BusinessToCustomer
"""
import base64
import re
from dataclasses import dataclass
from datetime import datetime

import requests
from decouple import config

SANDBOX_URL = 'https://sandbox.safaricom.co.ke'
PRODUCTION_URL = 'https://api.safaricom.co.ke'


@dataclass
class DarajaConfig:
    """One Daraja connection, wherever it came from ('admin' or 'env')."""
    source: str
    environment: str
    consumer_key: str
    consumer_secret: str
    shortcode: str
    passkey: str
    callback_url: str
    callback_secret: str
    pay_to_bank: bool
    paybill_number: str
    account_number: str
    enabled: bool = True

    @property
    def base_url(self):
        return PRODUCTION_URL if self.environment == 'production' else SANDBOX_URL

    def can_prompt(self):
        required = [self.consumer_key, self.consumer_secret, self.shortcode, self.passkey,
                    self.callback_url, self.callback_secret]
        if self.pay_to_bank:
            required += [self.paybill_number, self.account_number]
        return self.enabled and all(str(v).strip() for v in required)

    @property
    def full_callback_url(self):
        return f"{self.callback_url.rstrip('/')}/{self.callback_secret}/"


def env_config():
    return DarajaConfig(
        source='env',
        environment=config('MPESA_ENV', default='sandbox'),
        consumer_key=config('MPESA_CONSUMER_KEY', default=''),
        consumer_secret=config('MPESA_CONSUMER_SECRET', default=''),
        shortcode=config('MPESA_SHORTCODE', default=''),
        passkey=config('MPESA_PASSKEY', default=''),
        callback_url=config('MPESA_CALLBACK_URL', default=''),
        callback_secret=config('MPESA_CALLBACK_SECRET', default=''),
        pay_to_bank=config('MPESA_PAY_TO_BANK', default=False, cast=bool),
        # Where the money goes is only ever set in Admin > M-Pesa (Daraja), even when the keys
        # themselves still come from env vars.
        paybill_number=_saved('paybill_number'),
        account_number=_saved('account_number'),
    )


def _saved(field):
    from .models import MpesaSettings

    row = MpesaSettings.current()
    return getattr(row, field, '') if row is not None else ''


def admin_config(row):
    return DarajaConfig(
        source='admin',
        environment=row.environment,
        consumer_key=row.consumer_key,
        consumer_secret=row.consumer_secret,
        shortcode=row.shortcode,
        passkey=row.passkey,
        callback_url=row.callback_url,
        callback_secret=row.callback_secret,
        pay_to_bank=row.pay_to_bank,
        paybill_number=row.paybill_number,
        account_number=row.account_number,
        # Switched on AND proven by Test connection - untested keys never reach clients.
        enabled=row.is_enabled and row.last_test_ok,
    )


def active_config():
    """The keys saved in Admin > M-Pesa (Daraja) once they're complete, else the env vars - so a
    server that already runs on env vars keeps working until a superadmin saves keys."""
    from .models import MpesaSettings

    row = MpesaSettings.current()
    if row is not None and row.has_keys():
        return admin_config(row)
    return env_config()


def callback_secrets():
    """Every secret a genuine callback may carry - the admin-saved one and the env one, so
    prompts sent just before a switch still get their result recorded."""
    from .models import MpesaSettings

    secrets = [config('MPESA_CALLBACK_SECRET', default='')]
    row = MpesaSettings.current()
    if row is not None:
        secrets.append(row.callback_secret)
    return [s for s in secrets if s]


def prompts_configured():
    """Whether an M-Pesa PIN prompt can be sent at all - every Daraja STK setting is present (and,
    for admin-saved keys, M-Pesa is switched on). Pages use this to offer Pay now only when it can
    actually work."""
    return active_config().can_prompt()


def pays_to_bank():
    """True when prompts pay straight into the company's bank account through its bank's Paybill
    (PartyB = the bank's Paybill, AccountReference = the account number) rather than into the
    shortcode itself - the same routing Rentipay uses for landlords paid into a bank (tested live
    there: "Ksh1.00 sent to Absa Bank Kenya PLC for account ..."). The Daraja keys can belong to
    any STK-enabled shortcode; the money never lands on it."""
    return active_config().pay_to_bank


def payment_destination():
    """(paybill, account) customers are told to pay SilverLake manually - exactly what an admin
    entered under Admin > M-Pesa (Daraja) > Where payments go (or, with pay-to-bank off, the short
    code with no account). ('', '') until it's set - nothing is hardcoded."""
    from .models import MpesaSettings

    row = MpesaSettings.current()
    if row is None:
        return '', ''
    if row.pay_to_bank and row.paybill_number:
        return row.paybill_number, row.account_number
    return row.shortcode, ''


def payment_bank_name():
    """The bank name an admin entered for SilverLake's own account ('' if none)."""
    return _saved('bank_name') if _saved('pay_to_bank') else ''


def _transaction_desc(text):
    """Safaricom's TransactionDesc: up to 13 letters, digits and spaces."""
    cleaned = ' '.join(re.sub(r'[^A-Za-z0-9 ]', '', text or '').split())
    return cleaned[:13] or 'SilverLake'


def get_access_token(cfg=None):
    cfg = cfg or active_config()
    response = requests.get(
        f'{cfg.base_url}/oauth/v1/generate?grant_type=client_credentials',
        auth=(cfg.consumer_key, cfg.consumer_secret),
        timeout=15,
    )
    response.raise_for_status()
    return response.json()['access_token']


def initiate_stk_push(phone_number, amount, account_reference, transaction_desc, cfg=None, destination=None):
    """`destination` (payments.pay_accounts.Destination) sends the money to a car owner's own
    Paybill, bank account or Till instead of SilverLake's - still sent with the platform's keys,
    the Rentipay routing. Without it, SilverLake's own account (cfg) is paid."""
    cfg = cfg or active_config()
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    password = base64.b64encode(f'{cfg.shortcode}{cfg.passkey}{timestamp}'.encode()).decode()

    transaction_type = 'CustomerPayBillOnline'
    party_b = cfg.shortcode
    if destination is not None:
        if destination.kind == 'till':
            transaction_type = 'CustomerBuyGoodsOnline'
            party_b = destination.till_number
        elif destination.kind in ('paybill', 'bank'):
            party_b = destination.paybill_number
            account_reference = destination.account_number or account_reference
        else:
            raise ValueError("An M-Pesa phone number can't receive a payment prompt.")
    elif cfg.pay_to_bank:
        # Straight to the bank account: the bank's Paybill as the recipient, the account number
        # as the reference (that's what the bank credits it by). Payments are matched back to
        # the booking by CheckoutRequestID in the callback, never by this reference.
        party_b = cfg.paybill_number
        account_reference = cfg.account_number

    payload = {
        'BusinessShortCode': cfg.shortcode,
        'Password': password,
        'Timestamp': timestamp,
        'TransactionType': transaction_type,
        'Amount': int(amount),
        'PartyA': phone_number,
        'PartyB': party_b,
        'PhoneNumber': phone_number,
        'CallBackURL': cfg.full_callback_url,
        'AccountReference': account_reference,
        'TransactionDesc': _transaction_desc(transaction_desc),
    }

    response = requests.post(
        f'{cfg.base_url}/mpesa/stkpush/v1/processrequest',
        json=payload,
        headers={'Authorization': f'Bearer {get_access_token(cfg)}'},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()


# Daraja's "The transaction is being processed" error on a status check - the customer may still
# be entering their PIN. Not an outcome: ask again later. (Rentipay saw this live.)
STK_STILL_PROCESSING = '500.001.1001'


class StkQueryError(Exception):
    """Safaricom couldn't be asked, or gave an answer that isn't an outcome."""


def query_stk_status(checkout_request_id, cfg=None):
    """Asks Safaricom what happened to a prompt whose callback hasn't arrived - the same check
    Rentipay runs. Returns 'paid', 'failed' or 'pending'; raises StkQueryError if it can't ask.
    Must use the keys of the short code that sent the prompt (the active ones)."""
    cfg = cfg or active_config()
    if not cfg.can_prompt():
        raise StkQueryError('M-Pesa prompts are not configured.')
    timestamp = datetime.now().strftime('%Y%m%d%H%M%S')
    password = base64.b64encode(f'{cfg.shortcode}{cfg.passkey}{timestamp}'.encode()).decode()
    try:
        response = requests.post(
            f'{cfg.base_url}/mpesa/stkpushquery/v1/query',
            json={'BusinessShortCode': cfg.shortcode, 'Password': password, 'Timestamp': timestamp,
                  'CheckoutRequestID': checkout_request_id},
            headers={'Authorization': f'Bearer {get_access_token(cfg)}'},
            timeout=15,
        )
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise StkQueryError(f'Could not reach Safaricom: {exc}') from exc
    if response.status_code != 200 or str(data.get('ResponseCode', '0')) != '0':
        if str(data.get('errorCode', '')) == STK_STILL_PROCESSING:
            return 'pending'
        raise StkQueryError(data.get('errorMessage') or data.get('ResponseDescription') or response.text)
    result_code = int(data.get('ResultCode', -1))
    # 4999 "The transaction is still under processing" on a status check means wait, not fail.
    if result_code == 4999 and 'processing' in (data.get('ResultDesc') or '').lower():
        return 'pending'
    return 'paid' if result_code == 0 else 'failed'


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

    cfg = env_config()  # B2C is its own Daraja product - still configured by env vars only
    response = requests.post(
        f'{cfg.base_url}/mpesa/b2c/v1/paymentrequest',
        json=payload,
        headers={'Authorization': f'Bearer {get_access_token(cfg)}'},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()
