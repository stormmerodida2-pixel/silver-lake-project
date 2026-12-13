import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from bookings.models import Booking, booking_reference
from drivers.models import Driver
from fleet.models import FleetPartner

from .fields import EncryptedTextField


class PaymentMethod(models.TextChoices):
    MPESA = 'mpesa', 'M-Pesa'
    CARD = 'card', 'Card'
    CASH = 'cash', 'Cash'
    # A customer sending money directly to SilverLake's own bank account, self-declared via the
    # no-login pay page (see payments.views.token_declare_bank_transfer_payment) and confirmed by
    # staff once it's seen on the bank statement (see payments.services.confirm_offline_payment) -
    # unlike CASH/CARD this is never driver-mediated, so it works even on a self-drive booking
    # with no driver assigned at all.
    BANK_TRANSFER = 'bank_transfer', 'Bank Transfer'
    # A customer's own referral credit applied as a discount (see payments.services.
    # redeem_referral_credit) - always created SUCCESSFUL immediately, since there's no
    # gateway or driver confirmation involved, unlike every other method here.
    CREDIT = 'credit', 'Referral Credit'
    # A government-contract or corporate-account invoice settling, weeks or months after the
    # trip - staff-recorded once it actually clears (see
    # core.views.AdminBookingViewSet.record_invoice_payment), never created automatically the
    # way an M-Pesa/card payment is.
    INVOICE = 'invoice', 'Invoice'


class PaymentStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    SUCCESSFUL = 'successful', 'Successful'
    FAILED = 'failed', 'Failed'


class Payment(models.Model):
    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='payments')
    method = models.CharField(max_length=20, choices=PaymentMethod.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=15, choices=PaymentStatus.choices, default=PaymentStatus.PENDING)

    # M-Pesa Daraja STK Push fields
    mpesa_checkout_request_id = models.CharField(max_length=100, blank=True)
    mpesa_receipt_number = models.CharField(max_length=50, blank=True)
    phone_number = models.CharField(max_length=20, blank=True)

    # Card payment gateway reference (e.g. Flutterwave/Stripe transaction id)
    card_transaction_ref = models.CharField(max_length=100, blank=True)

    # Set for cash payments a driver reports on the spot (e.g. a walk-up client who paid cash
    # instead of via M-Pesa) - keeps an audit trail of who vouched for the money being received.
    recorded_by_driver = models.ForeignKey(
        Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name='cash_payments_recorded',
    )
    note = models.CharField(max_length=200, blank=True)

    # Set when staff nudge the driver about this payment - either to confirm it while still
    # PENDING, or to redeposit the cash into the Paybill once it's SUCCESSFUL but still
    # undeposited (see PaymentViewSet.remind / .remind_deposit). Safe to share one field since a
    # payment is only ever in one of those two states at a time, never both.
    last_reminded_at = models.DateTimeField(null=True, blank=True)

    # A customer can flag a self-reported cash payment as wrong/never received, via the no-login
    # link in their cash_payment_recorded email - the one independent check on a driver's own
    # word, since there's no gateway confirming a cash handoff the way M-Pesa confirms itself.
    is_disputed = models.BooleanField(default=False)
    disputed_at = models.DateTimeField(null=True, blank=True)
    dispute_note = models.TextField(blank=True)

    # Set when staff clear a dispute after investigating (see PaymentViewSet.resolve_dispute) -
    # kept separate from dispute_note (the customer's own complaint) rather than overwriting it,
    # so both sides of the story stay on record.
    dispute_resolution_note = models.TextField(blank=True)
    dispute_resolved_at = models.DateTimeField(null=True, blank=True)

    # Set when the payment was started from an invoice's Pay now (or staff sending its prompt) -
    # lets an invoice cap how many M-Pesa prompts its public link can fire (see
    # payments.invoices.PROMPTS_PER_INVOICE_PER_HOUR) and show what was paid against it.
    invoice = models.ForeignKey(
        'Invoice', null=True, blank=True, on_delete=models.SET_NULL, related_name='payments',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_method_display()} - {self.amount} ({self.status})'


class PayAccountKind(models.TextChoices):
    PAYBILL = 'paybill', 'M-Pesa Paybill'
    BANK = 'bank', "Bank account (through the bank's Paybill)"
    TILL = 'till', 'M-Pesa Till (Buy Goods)'
    PHONE = 'phone', 'M-Pesa phone number'


class PayAccount(models.Model):
    """Where a car owner gets paid - a FleetPartner or an individual driver-partner (exactly one
    of `organization`/`driver` is set). Once an owner has one, new bookings on their cars pay
    them directly (Booking.pays_owner_directly): M-Pesa prompts go straight to this account using
    the platform's Daraja keys (Rentipay's routing), and SilverLake bills the owner its platform
    fee monthly instead of collecting the money and paying the owner out. SilverLake's own cars
    keep paying the account in MpesaSettings.

    A Paybill, bank account (via the bank's Paybill) or Till can receive M-Pesa prompts; a plain
    M-Pesa phone number can't - customers of those owners pay from the M-Pesa menu (Send Money).
    Edited, never deleted, so a booking already marked to pay the owner always has somewhere to
    pay."""

    organization = models.OneToOneField(
        FleetPartner, null=True, blank=True, on_delete=models.CASCADE, related_name='pay_account',
    )
    driver = models.OneToOneField(Driver, null=True, blank=True, on_delete=models.CASCADE, related_name='pay_account')
    kind = models.CharField(max_length=10, choices=PayAccountKind.choices)
    # Paybill, or the bank's Paybill for kind=bank (e.g. Co-op 400200).
    paybill_number = models.CharField(max_length=10, blank=True)
    # The account at that Paybill/bank. Optional for a plain Paybill (the booking reference is
    # used), required for a bank account.
    account_number = models.CharField(max_length=30, blank=True)
    bank_name = models.CharField(max_length=80, blank=True)
    till_number = models.CharField(max_length=10, blank=True)
    phone_number = models.CharField(max_length=20, blank=True)
    # The name M-Pesa shows the customer when they pay - lets them check it's the right owner.
    account_name = models.CharField(max_length=100, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(organization__isnull=False, driver__isnull=True)
                    | models.Q(organization__isnull=True, driver__isnull=False)
                ),
                name='pay_account_one_owner',
            ),
        ]

    def __str__(self):
        return f'{self.owner_name}: {self.describe()}'

    @property
    def owner_name(self):
        return self.organization.name if self.organization_id else self.driver.full_name

    @property
    def can_prompt(self):
        return self.kind != PayAccountKind.PHONE

    def describe(self):
        """One line customers and staff read: where the money goes."""
        if self.kind == PayAccountKind.BANK:
            return f'{self.bank_name or "Bank"} - Paybill {self.paybill_number}, Account {self.account_number}'
        if self.kind == PayAccountKind.PAYBILL:
            return f'Paybill {self.paybill_number}' + (f', Account {self.account_number}' if self.account_number else '')
        if self.kind == PayAccountKind.TILL:
            return f'Till {self.till_number}'
        return f'M-Pesa {self.phone_number}'


def _new_callback_secret():
    import secrets

    return secrets.token_urlsafe(24)


class MpesaSettings(models.Model):
    """The company's Safaricom Daraja connection, entered by a platform superadmin in Admin >
    M-Pesa (Daraja) instead of server environment variables - one row (pk=1), like Rentipay's
    PlatformDarajaConfig. Once complete it takes over from the MPESA_* env vars (see
    payments.mpesa.active_config). Secrets are encrypted at rest and never sent back to the browser.

    Where the money goes is separate from whose keys send the prompt: with pay_to_bank on, prompts
    pay straight into `paybill_number`/`account_number` (a bank's Paybill and the account there),
    whatever shortcode the keys belong to - Rentipay's bank routing."""

    class Environment(models.TextChoices):
        SANDBOX = 'sandbox', 'Sandbox (testing)'
        PRODUCTION = 'production', 'Production (live money)'

    environment = models.CharField(max_length=10, choices=Environment.choices, default=Environment.SANDBOX)
    shortcode = models.CharField(
        'business short code', max_length=20, blank=True,
        help_text='The Paybill/Till your Daraja app is approved for - it sends the prompts.',
    )
    consumer_key = EncryptedTextField(blank=True)
    consumer_secret = EncryptedTextField(blank=True)
    passkey = EncryptedTextField(blank=True, help_text='Lipa na M-Pesa Online passkey issued by Safaricom.')
    callback_url = models.URLField(
        blank=True, help_text="Public HTTPS address of this site's /api/payments/mpesa/callback/ endpoint.",
    )
    # Appended to callback_url so a forged "payment succeeded" request can't be posted without it -
    # Safaricom doesn't sign callbacks. Generated here; nobody needs to type it.
    callback_secret = models.CharField(max_length=64, default=_new_callback_secret, editable=False)
    pay_to_bank = models.BooleanField(
        default=True, help_text='Pay straight into the bank account below instead of into the short code.',
    )
    paybill_number = models.CharField(max_length=20, blank=True, help_text="The bank's Paybill, e.g. 400200.")
    account_number = models.CharField(max_length=30, blank=True, help_text='Your account number at that bank.')
    bank_name = models.CharField(max_length=80, blank=True, help_text='Shown to customers, e.g. on the footer and FAQ.')
    # On by default: prompts start reaching clients as soon as the keys are complete AND pass Test
    # connection (see payments.mpesa.admin_config) - never before. Turning it off pauses them.
    is_enabled = models.BooleanField(
        default=True, help_text='Offer M-Pesa prompts to clients once the keys pass Test connection.',
    )
    last_tested_at = models.DateTimeField(null=True, blank=True)
    last_test_ok = models.BooleanField(default=False)
    last_error = models.CharField(max_length=255, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'M-Pesa (Daraja) settings'
        verbose_name_plural = 'M-Pesa (Daraja) settings'

    def __str__(self):
        return f'M-Pesa Daraja ({self.get_environment_display()})'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        # No defaults: SilverLake's own payment details live only here, entered by an admin.
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def current(cls):
        """The saved row, or None - never creates one (safe on every payment request)."""
        return cls.objects.filter(pk=1).first()

    def has_keys(self):
        return all([self.shortcode, self.consumer_key, self.consumer_secret, self.passkey])

    def is_complete(self):
        return self.has_keys() and bool(self.callback_url) and (
            not self.pay_to_bank or bool(self.paybill_number and self.account_number)
        )


# How long an invoice's private link keeps opening after it was made - long enough for a
# corporate client's 30-day terms plus some slack, short enough that a link forwarded around
# months ago stops showing the client's details. Staff can make a fresh invoice any time.
INVOICE_LINK_LIFETIME = timedelta(days=90)


class InvoiceStatus(models.TextChoices):
    UNPAID = 'unpaid', 'Unpaid'
    PARTLY_PAID = 'partly_paid', 'Partly paid'
    PAID = 'paid', 'Paid'
    OVERDUE = 'overdue', 'Overdue'
    CANCELLED = 'cancelled', 'Cancelled'


class Invoice(models.Model):
    """A numbered bill for a booking, sent to the client at a private no-login link
    (FRONTEND_URL/invoice/<token>) by SMS, WhatsApp or email - the same idea as Rentipay's tenant
    invoices. The page shows what's owed and, when Daraja is configured, Pay now sends an M-Pesa
    prompt to the client's phone; the money lands in the company Paybill/bank account (see
    payments.mpesa.initiate_stk_push and MPESA_PAY_TO_BANK).

    What's owed is always worked out live from the booking (balance_due), never frozen here, so
    a payment made any other way (cash, bank transfer, the booking page) is reflected on the
    invoice too. `amount` is only what the invoice was raised for, kept for the record."""

    booking = models.ForeignKey(Booking, on_delete=models.CASCADE, related_name='invoices')
    number = models.CharField(max_length=30, unique=True, blank=True)
    token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    due_date = models.DateField(null=True, blank=True)
    # Where it's sent and where Pay now prompts by default: the booking's own contact details
    # unless staff typed different ones (e.g. a company's accounts person, not the rider).
    phone_number = models.CharField(max_length=20, blank=True)
    email = models.EmailField(blank=True)
    note = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    sent_via = models.CharField(max_length=60, blank=True, help_text='Comma-separated: sms, email, whatsapp')
    is_cancelled = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.number} - booking {booking_reference(self.booking_id)}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.number:
            # Numbered from the primary key once it exists: unique and ever-increasing without a
            # separate counter that two simultaneous invoices could race on.
            self.number = f'SL-INV-{self.created_at:%Y}-{self.pk:04d}'
            super().save(update_fields=['number'])

    @property
    def balance_due(self):
        return max(self.booking.balance_due, 0)

    @property
    def status(self):
        if self.is_cancelled:
            return InvoiceStatus.CANCELLED
        if self.booking.balance_due <= 0:
            return InvoiceStatus.PAID
        if self.due_date and timezone.localdate() > self.due_date:
            return InvoiceStatus.OVERDUE
        if self.payments.filter(status='successful').exists():
            return InvoiceStatus.PARTLY_PAID
        return InvoiceStatus.UNPAID

    @property
    def link_expires_at(self):
        return self.created_at + INVOICE_LINK_LIFETIME

    @property
    def is_link_expired(self):
        return self.is_cancelled or timezone.now() > self.link_expires_at

    @property
    def url(self):
        return f"{settings.FRONTEND_URL.rstrip('/')}/invoice/{self.token}"

    def mark_sent(self, how):
        methods = [m for m in self.sent_via.split(',') if m]
        if how not in methods:
            methods.append(how)
        self.sent_via = ','.join(methods)
        self.sent_at = timezone.now()
        self.save(update_fields=['sent_via', 'sent_at'])


class CashDeposit(models.Model):
    """A driver's record of depositing cash they collected from a customer into the company's
    Paybill - a separate real-world event from confirming the cash payment itself (confirming
    only records that the driver received money from the customer, not that they've handed it
    over to the company). Required before the payout behind a cash Payment can be verified, and
    the deposited amount can never be less than what was collected (enforced in
    payments.services.log_cash_deposit) - without this, nothing stops a driver from quietly
    keeping part of the cash."""

    payment = models.OneToOneField(Payment, on_delete=models.CASCADE, related_name='cash_deposit')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    mpesa_reference = models.CharField(max_length=50, help_text='M-Pesa transaction code for the Paybill deposit')
    logged_by = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Deposit of {self.amount} for payment #{self.payment_id} (ref {self.mpesa_reference})'


class DriverPayout(models.Model):
    """What SilverLake owes for a with-driver booking, after the platform fee - to the
    individual driver-partner who owns the vehicle, or to the FleetPartner organization that
    owns it (exactly one of `driver`/`organization` is ever set, not enforced at the DB level -
    see Booking._ensure_driver_payout, the only place these get created). Same mechanism either
    way: staff verify (if the booking's payment was self-reported cash/card) then mark it paid
    with a reference once the money's actually been sent out by hand."""

    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name='driver_payout')
    # PROTECT, not CASCADE - deleting a driver/partner shouldn't silently take their payout
    # history (paid or not) with them. A driver with payouts on file has to be suspended, not
    # deleted; a FleetPartner with payouts on file can't be deleted at all (no suspend concept).
    driver = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.PROTECT, related_name='payouts')
    organization = models.ForeignKey(
        'fleet.FleetPartner', null=True, blank=True, on_delete=models.PROTECT, related_name='payouts',
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    is_paid = models.BooleanField(default=False)
    paid_at = models.DateTimeField(null=True, blank=True)
    payout_reference = models.CharField(max_length=100, blank=True, help_text='M-Pesa/bank reference used to pay the driver')
    notes = models.TextField(blank=True)

    # Set when the booking was confirmed off the back of a self-reported cash payment (no
    # independent gateway confirming it, unlike M-Pesa) - an admin must explicitly verify
    # before this payout can be marked paid, so a fabricated cash claim can't sail straight
    # through to a real payout.
    needs_verification = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    # Required, not optional - forces whoever verifies to actually record how they reconciled
    # it (e.g. "called customer, confirmed KES 5000 received"), rather than the button just
    # being clicked on trust.
    verification_note = models.TextField(blank=True)

    # Set when the booking behind this payout gets cancelled before the payout was disbursed -
    # a cancelled trip shouldn't still owe the driver their cut, but the record is kept (not
    # deleted) so there's a trail of what would have been paid.
    is_voided = models.BooleanField(default=False)
    voided_at = models.DateTimeField(null=True, blank=True)

    # Safaricom's own ID for an in-flight B2C disbursement (see
    # payments.services.initiate_payout_disbursement) - blank means no automated disbursement
    # has ever been attempted (manual Mark Paid is still the only path). Set the moment Safaricom
    # accepts the request, used to match its later result callback (see
    # payments.views.mpesa_b2c_result) back to this payout; cleared again once that callback
    # confirms success (mark_paid) or failure (b2c_failed_at set instead).
    b2c_conversation_id = models.CharField(max_length=100, blank=True)
    # Set if the most recent B2C attempt was declined or timed out - staff can retry (which
    # clears this) or fall back to Mark Paid. Distinct from is_voided, which is about the
    # underlying booking, not the disbursement mechanism.
    b2c_failed_at = models.DateTimeField(null=True, blank=True)

    # Set by payments.services.remind_aging_unpaid_payouts the first (and each subsequent) time
    # staff get an automated nudge that this payout has sat unpaid too long - see that
    # function's own docstring for why this uses a much longer grace period/cooldown than every
    # other reminder field in this file.
    aging_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        recipient = self.driver.full_name if self.driver_id else self.organization.name
        return f'{recipient} - KES {self.amount} ({"paid" if self.is_paid else "pending"})'

    def verify(self, note):
        self.is_verified = True
        self.verified_at = timezone.now()
        self.verification_note = note
        self.save(update_fields=['is_verified', 'verified_at', 'verification_note'])

    def mark_paid(self, reference=''):
        self.is_paid = True
        self.paid_at = timezone.now()
        if reference:
            self.payout_reference = reference
        # Clears any earlier failed-B2C-attempt marker too - whether this call came from the
        # B2C result callback succeeding on a retry, or staff falling back to a manual Mark Paid
        # after B2C failed, the payout is settled either way and shouldn't still show as failed.
        self.b2c_failed_at = None
        self.save(update_fields=['is_paid', 'paid_at', 'payout_reference', 'b2c_failed_at'])

        from .emails import send_payout_paid_email

        send_payout_paid_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        if self.driver_id:
            notify(
                NotificationEvent.PAYOUT_PAID, f'Your payout of KES {self.amount:,.2f} has been paid',
                driver=self.driver, link_path='/driver',
            )
        else:
            notify(
                NotificationEvent.PAYOUT_PAID, f'Your payout of KES {self.amount:,.2f} has been paid',
                organization=self.organization, link_path='/admin/payouts',
            )

    def void(self):
        self.is_voided = True
        self.voided_at = timezone.now()
        self.save(update_fields=['is_voided', 'voided_at'])


class RefundStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    ISSUED = 'issued', 'Issued'


class Refund(models.Model):
    """Tracks money owed back to a customer after a cancelled booking. Disbursement can either be
    manual (mark_issued, sent by hand) or automated via Safaricom's B2C API (see
    payments.services.initiate_refund_disbursement) - manual remains the default, always-available
    fallback either way."""

    booking = models.OneToOneField(Booking, on_delete=models.CASCADE, related_name='refund')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=15, choices=RefundStatus.choices, default=RefundStatus.PENDING)
    reference = models.CharField(max_length=100, blank=True, help_text='M-Pesa/bank reference used to send the refund')
    notes = models.TextField(blank=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # Mirrors DriverPayout.b2c_conversation_id/b2c_failed_at exactly - see that model's own
    # docstring for what each tracks. Blank means no automated disbursement has ever been
    # attempted on this refund.
    b2c_conversation_id = models.CharField(max_length=100, blank=True)
    b2c_failed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    @property
    def owed_by_owner(self):
        """The car's owner sends this refund, not SilverLake - the booking paid them directly."""
        return self.booking.pays_owner_directly

    def __str__(self):
        return f'Refund for booking {booking_reference(self.booking_id)} - KES {self.amount} ({self.status})'

    def mark_issued(self, reference=''):
        self.status = RefundStatus.ISSUED
        self.issued_at = timezone.now()
        if reference:
            self.reference = reference
        self.b2c_failed_at = None
        self.save(update_fields=['status', 'issued_at', 'reference', 'b2c_failed_at'])

        from .emails import send_refund_issued_email

        send_refund_issued_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.REFUND_ISSUED, f'Your refund of KES {self.amount:,.2f} has been issued',
            user=self.booking.user, link_path='/account/bookings',
        )


# How long an owner has to pay a monthly platform-fee invoice, from the day it's issued.
PLATFORM_FEE_PAYMENT_TERMS_DAYS = 14


class PlatformFeeInvoice(models.Model):
    """SilverLake's monthly bill to a car owner who is paid directly (Booking.pays_owner_directly):
    its platform fee on that owner's completed trips, plus any protection plans (platform-only
    revenue). The owner pays it by M-Pesa prompt into SilverLake's account (Admin > M-Pesa
    (Daraja)) from their own admin page or driver portal; a platform admin can also record a bank
    payment by hand. Overdue and unpaid, the owner's cars are hidden from the fleet until it's paid,
    unless a platform admin ticks keep_listed. See payments.platform_fees."""

    organization = models.ForeignKey(
        FleetPartner, null=True, blank=True, on_delete=models.PROTECT, related_name='platform_fee_invoices',
    )
    driver = models.ForeignKey(
        Driver, null=True, blank=True, on_delete=models.PROTECT, related_name='platform_fee_invoices',
    )
    period = models.DateField(help_text='First day of the month billed.')
    number = models.CharField(max_length=30, unique=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    due_date = models.DateField()
    is_cancelled = models.BooleanField(default=False)
    keep_listed = models.BooleanField(
        default=False, help_text="Keep this owner's cars listed even while this invoice is overdue.",
    )
    last_reminded_at = models.DateTimeField(null=True, blank=True)
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-period', '-issued_at']
        constraints = [
            models.UniqueConstraint(fields=['organization', 'period'], name='one_fee_invoice_per_org_month'),
            models.UniqueConstraint(fields=['driver', 'period'], name='one_fee_invoice_per_driver_month'),
        ]

    def __str__(self):
        return f'{self.number} - {self.owner_name}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.number:
            self.number = f'SL-FEE-{self.period:%Y%m}-{self.pk:04d}'
            super().save(update_fields=['number'])

    @property
    def owner_name(self):
        return self.organization.name if self.organization_id else self.driver.full_name

    @property
    def amount_paid(self):
        total = self.payments.filter(status='successful').aggregate(total=models.Sum('amount'))['total']
        return total or 0

    @property
    def balance_due(self):
        return max(self.amount - self.amount_paid, 0)

    @property
    def status(self):
        if self.is_cancelled:
            return 'cancelled'
        if self.balance_due <= 0:
            return 'paid'
        if timezone.localdate() > self.due_date:
            return 'overdue'
        if self.amount_paid > 0:
            return 'partly_paid'
        return 'unpaid'


class PlatformFeeLine(models.Model):
    """One completed owner-paid booking on a fee invoice. OneToOne on the booking, so a trip can
    never be billed twice."""

    invoice = models.ForeignKey(PlatformFeeInvoice, on_delete=models.CASCADE, related_name='lines')
    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name='platform_fee_line')
    fare = models.DecimalField(max_digits=12, decimal_places=2, help_text='Trip total minus protection plan.')
    fee_percent = models.DecimalField(max_digits=5, decimal_places=2)
    fee_amount = models.DecimalField(max_digits=12, decimal_places=2)
    protection_plan_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2, help_text='fee_amount + protection_plan_amount')

    class Meta:
        ordering = ['booking__end_date', 'booking_id']


class PlatformFeePayment(models.Model):
    """Money received against a fee invoice - an M-Pesa prompt the owner approved, or a payment a
    platform admin recorded by hand."""

    METHOD_CHOICES = [('mpesa', 'M-Pesa prompt'), ('manual', 'Recorded by admin')]

    invoice = models.ForeignKey(PlatformFeeInvoice, on_delete=models.CASCADE, related_name='payments')
    method = models.CharField(max_length=10, choices=METHOD_CHOICES)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    status = models.CharField(max_length=15, choices=PaymentStatus.choices, default=PaymentStatus.PENDING)
    phone_number = models.CharField(max_length=20, blank=True)
    mpesa_checkout_request_id = models.CharField(max_length=100, blank=True, db_index=True)
    mpesa_receipt_number = models.CharField(max_length=50, blank=True)
    note = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
