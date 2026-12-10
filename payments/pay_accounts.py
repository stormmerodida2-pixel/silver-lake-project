"""Where a booking's money goes - the car's owner (payments.models.PayAccount) or SilverLake.

A booking on a car owned by a FleetPartner or a driver-partner who has set a PayAccount is
created with Booking.pays_owner_directly = True: every M-Pesa prompt for it pays the owner's
Paybill, bank account (through the bank's Paybill) or Till using the platform's Daraja keys - the
same routing Rentipay uses to pay landlords directly - and the payment pages show the owner's
details for paying manually. Everything else (SilverLake's own cars, owners who haven't set an
account, bookings made before) keeps paying SilverLake's account (payments.mpesa.active_config).
"""
import re
from dataclasses import asdict, dataclass

from .models import PayAccount, PayAccountKind

# M-Pesa carried a 13-digit bank account whole on Rentipay; Kenyan accounts run to 16.
ACCOUNT_NUMBER_MAX = 20


@dataclass
class Destination:
    """Where a payment goes, in the shape both the M-Pesa client and the pages need."""
    kind: str  # paybill | bank | till | phone
    paybill_number: str = ''
    account_number: str = ''
    bank_name: str = ''
    till_number: str = ''
    phone_number: str = ''
    account_name: str = ''
    owner_name: str = ''  # '' when it's SilverLake itself
    to_owner: bool = False

    @property
    def can_prompt(self):
        return self.kind != PayAccountKind.PHONE

    def as_dict(self):
        return {**asdict(self), 'can_prompt': self.can_prompt}


def owner_of(vehicle):
    """('organization', FleetPartner) / ('driver', Driver) for a car with an external owner,
    else (None, None) for SilverLake's own - the same ownership rules as
    fleet.models.Vehicle._document_responsible_party."""
    if vehicle.owner_id:
        return 'organization', vehicle.owner
    if not vehicle.is_company_owned and vehicle.driver_id:
        return 'driver', vehicle.driver
    return None, None


def pay_account_for(kind, owner):
    if kind == 'organization':
        return PayAccount.objects.filter(organization=owner).first()
    if kind == 'driver':
        return PayAccount.objects.filter(driver=owner).first()
    return None


def owner_pay_account(vehicle):
    """The owner's PayAccount if this car has an external owner who has set a complete one."""
    kind, owner = owner_of(vehicle)
    account = pay_account_for(kind, owner)
    if account is None or validate_details(account.kind, _details(account)):
        return None
    return account


def _details(account):
    return {
        'paybill_number': account.paybill_number, 'account_number': account.account_number,
        'bank_name': account.bank_name, 'till_number': account.till_number,
        'phone_number': account.phone_number, 'account_name': account.account_name,
    }


def platform_destination():
    from . import mpesa

    # SilverLake's manual payment details are always its bank account through the bank's
    # Paybill (mpesa.payment_destination); prompts follow the admin's pay-to-bank setting.
    paybill, account = mpesa.payment_destination()
    kind = PayAccountKind.BANK if account else PayAccountKind.PAYBILL
    return Destination(kind=kind, paybill_number=paybill, account_number=account, bank_name=mpesa.payment_bank_name())


def booking_destination(booking):
    """Where this booking's money goes. A booking marked to pay its owner keeps doing so even if
    the account is later edited (the latest details are used)."""
    if booking.pays_owner_directly:
        kind, owner = owner_of(booking.vehicle)
        account = pay_account_for(kind, owner)
        if account is not None:
            return Destination(kind=account.kind, owner_name=account.owner_name, to_owner=True, **_details(account))
    return platform_destination()


def validate_details(kind, data):
    """{field: message} for a pay account's details - empty when they're usable."""
    errors = {}
    digits = lambda v: re.sub(r'\s', '', v or '')  # noqa: E731
    if kind not in PayAccountKind.values:
        return {'kind': 'Choose Paybill, bank account, Till or M-Pesa number.'}
    if kind in (PayAccountKind.PAYBILL, PayAccountKind.BANK):
        if not re.fullmatch(r'\d{5,7}', digits(data.get('paybill_number'))):
            errors['paybill_number'] = 'Enter the Paybill number (5 to 7 digits), e.g. 400200.'
        account = digits(data.get('account_number'))
        if kind == PayAccountKind.BANK and not account:
            errors['account_number'] = 'Enter your account number at the bank.'
        elif account and (len(account) > ACCOUNT_NUMBER_MAX or not account.isalnum()):
            errors['account_number'] = f'Letters and digits only, up to {ACCOUNT_NUMBER_MAX}.'
    elif kind == PayAccountKind.TILL:
        if not re.fullmatch(r'\d{5,8}', digits(data.get('till_number'))):
            errors['till_number'] = 'Enter the Till number (5 to 8 digits).'
    elif kind == PayAccountKind.PHONE:
        from .services import _normalize_mpesa_phone

        if not re.fullmatch(r'254[17]\d{8}', _normalize_mpesa_phone(data.get('phone_number'))):
            errors['phone_number'] = 'Enter a Safaricom number, like 0712 345 678.'
    return errors


def clean_details(kind, data):
    """The fields that matter for `kind`, normalised; the rest blanked."""
    from .services import _normalize_mpesa_phone

    strip = lambda v: re.sub(r'\s', '', v or '')  # noqa: E731
    out = {f: '' for f in ('paybill_number', 'account_number', 'bank_name', 'till_number', 'phone_number')}
    out['account_name'] = (data.get('account_name') or '').strip()[:100]
    if kind in (PayAccountKind.PAYBILL, PayAccountKind.BANK):
        out['paybill_number'] = strip(data.get('paybill_number'))
        out['account_number'] = strip(data.get('account_number'))
        if kind == PayAccountKind.BANK:
            out['bank_name'] = (data.get('bank_name') or '').strip()[:80]
    elif kind == PayAccountKind.TILL:
        out['till_number'] = strip(data.get('till_number'))
    elif kind == PayAccountKind.PHONE:
        out['phone_number'] = _normalize_mpesa_phone(data.get('phone_number'))
    return out


# Shown wherever SilverLake's own Paybill would appear before an admin has entered it in
# Admin > M-Pesa (Daraja) > Where payments go.
NOT_SET_UP = "Payment details aren't set up yet - please contact SilverLake to pay."


def manual_instructions(destination):
    """How to pay this destination from the M-Pesa menu, as one plain sentence."""
    d = destination
    to = f' ({d.account_name})' if d.account_name else ''
    if d.kind == PayAccountKind.TILL:
        return f'On M-Pesa, choose Lipa na M-Pesa > Buy Goods and Services: Till {d.till_number}{to}.'
    if d.kind == PayAccountKind.PHONE:
        local = '0' + d.phone_number[3:] if d.phone_number.startswith('254') else d.phone_number
        return f'On M-Pesa, choose Send Money to {local}{to}.'
    if not d.paybill_number:
        return NOT_SET_UP
    account = f', Account No. {d.account_number}' if d.account_number else ''
    return f'On M-Pesa, choose Lipa na M-Pesa > Pay Bill: Paybill {d.paybill_number}{account}{to}.'
