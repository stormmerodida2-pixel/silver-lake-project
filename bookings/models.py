import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone

from core.images import optimize_image
from core.validators import validate_kenyan_phone_number
from discounts.models import DiscountCode
from drivers.models import Driver
from fleet.models import Vehicle

from .validators import validate_document_content, validate_file_size

DOCUMENT_EXTENSIONS = FileExtensionValidator(['pdf', 'jpg', 'jpeg', 'png'])


class ServiceType(models.TextChoices):
    WITH_DRIVER = 'with_driver', 'Book with Driver'
    SELF_DRIVE = 'self_drive', 'Self Drive'


class BookingStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    CONFIRMED = 'confirmed', 'Confirmed'
    ONGOING = 'ongoing', 'Ongoing'
    COMPLETED = 'completed', 'Completed'
    CANCELLED = 'cancelled', 'Cancelled'


class BookingSource(models.TextChoices):
    ONLINE = 'online', 'Online'
    DRIVER_ONSITE = 'driver_onsite', 'Driver (on-site)'
    ADMIN = 'admin', 'Staff (Admin)'


# Bookings in these statuses hold the vehicle; cancelled/completed ones don't block dates.
BLOCKING_BOOKING_STATUSES = [BookingStatus.PENDING, BookingStatus.CONFIRMED, BookingStatus.ONGOING]

# How long an assigned driver has to acknowledge an online booking before it's considered
# overdue (see Booking.acknowledgment_deadline / payments.scheduler's automated escalation
# sweep) - a same-day pickup gets a tighter window than one booked further in advance, since a
# customer who needs a car today can't wait as long to find out the driver has actually seen it.
ACKNOWLEDGMENT_DEADLINE_SAME_DAY = timedelta(hours=1)
ACKNOWLEDGMENT_DEADLINE_FUTURE = timedelta(hours=2)

# How long the no-login customer_token link (payment page + cash-payment dispute page) stays
# reachable after a booking's own end_date - long enough to cover a customer settling a balance
# or disputing a cash payment shortly after the trip, short enough that the link doesn't stay
# permanently live in an old email forever (see Booking.customer_token_expires_at).
CUSTOMER_TOKEN_GRACE_PERIOD = timedelta(days=14)

# Self-drive costs more than the vehicle's own with-driver rate - the customer is driving
# SilverLake's own vehicle themselves, which carries more risk/liability than a booking with a
# driver at the wheel. Applied to the whole booked total (see Booking.save()), not per day.
SELF_DRIVE_SURCHARGE_PERCENT = Decimal('3')


class ProtectionPlan(models.Model):
    """An admin-configurable damage-waiver tier a customer can optionally add to a self-drive
    booking (see Booking.protection_plan) to reduce their liability excess - priced per rental
    day, like Vehicle.price_per_day, not a flat fee. Never offered on with-driver bookings (see
    Booking.clean()). Not single-use/redeemed like discounts.DiscountCode - a reusable priced
    catalog item, closer in shape to fleet.VehicleCategory (admin CRUD + public read-only list a
    customer picks from) than to a promo code."""

    name = models.CharField(max_length=50, unique=True)
    price_per_day = models.DecimalField(max_digits=10, decimal_places=2)
    excess_reduction_description = models.CharField(
        max_length=200, blank=True,
        help_text='Customer-facing summary, e.g. "Reduces your excess to KES 20,000".',
    )
    # Lets an admin retire a tier without deleting it and losing history on bookings that already
    # carry it - mirrors VehicleCategory.is_active / DiscountCode.is_active.
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0, help_text='Display order, lowest first.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'price_per_day']

    def __str__(self):
        return f'{self.name} (KES {self.price_per_day}/day)'


def booking_reference(booking_id):
    """How a booking is named to people: 'SL-0042'. Display only; lookups still use the id."""
    return f'SL-{int(booking_id):04d}' if booking_id else ''


class Booking(models.Model):
    DEPOSIT_PERCENT = Decimal('30')
    # SilverLake's cut of a with-driver booking; the rest is paid out to the assigned driver.
    # Self-drive bookings have no driver payout, so the platform keeps the full amount either way.
    PLATFORM_FEE_PERCENT = Decimal('15')

    # PROTECT, not CASCADE - deleting a user shouldn't silently take their payment/payout/
    # refund history with them. An account with bookings on file has to be suspended, not deleted.
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='bookings')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='bookings')
    driver = models.ForeignKey(Driver, on_delete=models.SET_NULL, null=True, blank=True, related_name='bookings')
    service_type = models.CharField(max_length=20, choices=ServiceType.choices)

    # Where the booking came from - lets admin tell walk-up trips a driver books on-site (no
    # customer login involved) apart from ones the customer created themselves online.
    source = models.CharField(max_length=20, choices=BookingSource.choices, default=BookingSource.ONLINE)
    # Lets a customer with no account (or who never logs in) open a no-login payment page for
    # this specific booking - shared with them directly by the driver.
    # Decided once, when the booking is created: True when the car's owner (a FleetPartner or a
    # driver-partner) has set where they get paid (payments.PayAccount). Every payment on the
    # booking then goes straight to the owner - M-Pesa prompts, manual Paybill details, cash -
    # no DriverPayout is created, refunds are the owner's to send, and SilverLake bills the owner
    # its platform fee instead. Never flips mid-booking, so money already collected one way is
    # never reconciled the other way. See payments.pay_accounts.
    pays_owner_directly = models.BooleanField(default=False, editable=False)
    customer_token = models.UUIDField(default=uuid.uuid4, editable=False, null=True, unique=True)

    # A company's trip (an employee's booking, or a government department's), arranged and paid
    # for under a recurring billing relationship rather than an ordinary customer paying up
    # front - see Booking.confirm_corporate_account, bills_via_invoice,
    # _complete_if_ended_and_paid, and _ensure_driver_payout, all of which treat this booking's
    # (permanently nonzero, until an invoice eventually clears) balance_due as expected rather
    # than something blocking the trip from starting, completing, or paying its driver out. Only
    # ever set by an admin (see core.views.AdminBookingViewSet.create_corporate) - never
    # something a customer can opt into themselves. PROTECT, not SET_NULL: unlike
    # discount_code/protection_plan (pricing inputs already baked into a locked-in KES amount),
    # this FK is the ongoing debtor on a booking that may still owe real money - losing the link
    # would leave a dangling, unattributable liability. Mirrors Booking.user's own PROTECT
    # reasoning (suspend via is_active=False, don't delete).
    corporate_account = models.ForeignKey(
        'core.CorporateAccount', on_delete=models.PROTECT, null=True, blank=True, related_name='bookings',
    )
    corporate_account_reference = models.CharField(
        max_length=100, blank=True, help_text='e.g. employee name/department or a PO number',
    )

    customer_name = models.CharField(max_length=100)
    customer_phone = models.CharField(max_length=20, validators=[validate_kenyan_phone_number])
    customer_email = models.EmailField(blank=True)

    pickup_location = models.CharField(max_length=200)
    dropoff_location = models.CharField(max_length=200, blank=True)
    # Captured only when the customer picks a suggestion from the address-autocomplete dropdown
    # (see frontend AddressAutocomplete.vue) rather than typing free text - always optional so a
    # booking still works exactly as before if they never select a suggestion, or if the
    # third-party geocoding search (Photon) is unreachable. Never required/validated against
    # pickup_location - the two are allowed to disagree (e.g. free-text edited after selecting).
    pickup_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    pickup_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    dropoff_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    dropoff_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    start_date = models.DateField()
    end_date = models.DateField()

    # Required for self-drive bookings only - the customer is the one driving, so we need
    # proof of a valid license and ID on file before handing over the vehicle.
    customer_license_number = models.CharField(max_length=50, blank=True)
    customer_license_document = models.FileField(
        upload_to='bookings/licenses/', blank=True, null=True,
        validators=[DOCUMENT_EXTENSIONS, validate_file_size, validate_document_content],
        help_text='Required for self-drive bookings',
    )
    customer_id_document = models.FileField(
        upload_to='bookings/ids/', blank=True, null=True,
        validators=[DOCUMENT_EXTENSIONS, validate_file_size, validate_document_content],
        help_text='National ID or passport copy, required for self-drive bookings',
    )

    total_amount = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)

    # An admin-generated single-use code (see discounts.DiscountCode) applied at booking
    # creation to reduce total_amount - never touched again afterward except by change_dates()
    # recomputing the same code's discount against the new total. SET_NULL: a discount code
    # being fully deleted later (unusual - normally just deactivated) shouldn't cascade into
    # losing this booking's own money/payment history.
    discount_code = models.ForeignKey(
        DiscountCode, on_delete=models.SET_NULL, null=True, blank=True, related_name='bookings',
    )
    # The actual KES amount discount_code took off total_amount at creation (or after a later
    # change_dates() recompute) - stored explicitly rather than re-derived from
    # discount_code.value, since a percentage code's real KES value depends on the total at the
    # time, and the code itself might later be deactivated or deleted.
    discount_amount = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)
    # The customer's own loyalty-tier discount (see accounts.LoyaltyTier), applied automatically
    # on top of discount_code's own reduction - no code needed, computed from whichever tier
    # their lifetime completed-trip count qualified for at the moment this booking was made.
    # Stored explicitly for the same reason discount_amount is: a KES value locked in at the
    # time, not re-derived later if the customer's tier (or the tier's own discount_percent)
    # later changes.
    loyalty_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)

    # An admin-configurable damage-waiver tier (see ProtectionPlan) the customer opted into at
    # checkout - self-drive only (see clean()), since a with-driver booking has SilverLake's own
    # driver at fault for any driving-caused damage, not the customer. SET_NULL, not
    # PROTECT/CASCADE: a tier being fully deleted later shouldn't cascade into losing this
    # booking's own payment history, matching discount_code's own reasoning.
    protection_plan = models.ForeignKey(
        'ProtectionPlan', on_delete=models.SET_NULL, null=True, blank=True, related_name='bookings',
    )
    # The actual KES amount protection_plan added to total_amount (price_per_day * rental_days at
    # creation, or after a later change_dates() recompute) - stored explicitly for the same reason
    # discount_amount is: a locked-in value, not re-derived if the tier's own price later changes.
    protection_plan_amount = models.DecimalField(max_digits=10, decimal_places=2, editable=False, default=0)

    status = models.CharField(max_length=20, choices=BookingStatus.choices, default=BookingStatus.PENDING)
    notes = models.TextField(blank=True)

    # Set once the assigned driver has acknowledged this booking on their dashboard. Purely
    # informational - doesn't gate confirmation/payment, just lets the driver keep track of
    # what they've actually seen. Driver-onsite bookings are self-acknowledged at creation
    # (the driver already knows about their own walk-up booking).
    driver_acknowledged_at = models.DateTimeField(null=True, blank=True)

    # Set once an online booking's driver-acknowledgment deadline passes with no acknowledgment
    # (see acknowledgment_deadline / payments.scheduler's automated escalation sweep) and staff
    # have been alerted - fires at most once per booking, so staff aren't re-emailed on every
    # scheduler tick once they've already been told.
    ack_escalated_at = models.DateTimeField(null=True, blank=True)

    # Driver-confirmed facts about the physical trip, separate from payment status - paying in
    # full doesn't mean the car has actually been handed over or returned yet (the balance is
    # only due "on or before pickup," so it can clear before the trip even starts). See
    # start_trip()/end_trip().
    trip_started_at = models.DateTimeField(null=True, blank=True)
    trip_ended_at = models.DateTimeField(null=True, blank=True)

    # Set when staff nudge the driver about this booking's outstanding balance - see
    # core.views.AdminBookingViewSet.remind_balance. Separate from Payment.last_reminded_at, which is about a
    # specific already-declared payment; this is about the booking simply not being fully paid
    # yet, whether or not anything has been declared.
    last_balance_reminder_at = models.DateTimeField(null=True, blank=True)

    # Set when the driver taps "Notify customer - I'm arriving" (see
    # bookings.views.DriverNotifyArrivingView) - a manual signal rather than automatic GPS
    # proximity detection, since the app has no pickup coordinates to compute distance against
    # (pickup_location is free text) and a driver's own judgment of "I'm close" is more reliable
    # than an approximate calculation anyway. Gated on a cooldown, not a strict one-time flag, so
    # a genuinely delayed driver can send it again without staff intervention.
    driver_arriving_notified_at = models.DateTimeField(null=True, blank=True)

    # Set once a stuck payment/deposit issue on this booking has sat unresolved long enough that
    # the automated reminder sweep gives up on the driver and alerts staff directly instead (see
    # payments.services.escalate_stuck_bookings) - fires at most once per booking, so staff aren't
    # re-emailed on every scheduler tick once they've already been told.
    payment_escalated_at = models.DateTimeField(null=True, blank=True)

    # Set once the automated pre-trip reminder (SMS + email, sent the day before pickup - see
    # bookings.services.send_pickup_reminders) has gone out for this booking - fires at most once.
    pickup_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # Set once the automated review-invite follow-up (see bookings.services.send_review_reminders)
    # has gone out for this booking - fires at most once, and only if the customer still hasn't
    # left a review by then (see the `review__isnull` check there).
    review_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # Set once each by bookings.services.send_unpaid_booking_followups: the "your booking isn't
    # paid yet" nudge a couple of hours in, and the last call a few hours before
    # expire_stale_pending_bookings releases the car. Each fires at most once.
    payment_followup_sent_at = models.DateTimeField(null=True, blank=True)
    payment_final_notice_sent_at = models.DateTimeField(null=True, blank=True)

    # Set (and re-set) by the automated aging-corporate-invoice reminder sweep - see
    # bookings.services.remind_aging_corporate_invoices. Unlike the mostly one-time reminder
    # fields above, this one re-fires on a cooldown rather than just once, since an invoice
    # left unpaid past the first nudge is worth resurfacing periodically, not just flagged and
    # forgotten.
    invoice_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # Set once (at mark_cancelled time) to whichever refund rule actually applied to this
    # specific cancellation - never re-derived afterwards, since a staff driver-fault override
    # can't be reconstructed later from driver_acknowledged_at alone. Needed so a late-arriving
    # payment (see _reconcile_refund_after_late_payment) bumps the refund by the same rule the
    # cancellation itself used, not a freshly re-computed one. None (treated as full refund) for
    # any booking cancelled before this field existed.
    cancellation_full_refund = models.BooleanField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.customer_name} - {self.vehicle} ({self.start_date} to {self.end_date})'

    @property
    def reference(self):
        return booking_reference(self.pk)

    def _apply_default_driver(self):
        """A with-driver booking defaults to the vehicle's own assigned driver if none was given -
        the public booking flow never lets a customer pick a driver directly (there's no such
        field on the form), so without this, every online with-driver booking would silently end
        up with no driver at all: no payout, no notification, nothing."""
        if (
            self.service_type == ServiceType.WITH_DRIVER
            and not self.driver_id
            and self.vehicle_id
            and self.vehicle.driver_id
        ):
            self.driver_id = self.vehicle.driver_id

    def clean(self):
        self._apply_default_driver()

        # Only enforced on brand-new bookings (no pk yet) - once a booking exists, its start
        # date shouldn't become invalid retroactively just because time passed while it sat
        # pending, or block an unrelated field update (e.g. a note) on an older booking.
        if self.pk is None and self.start_date and self.start_date < timezone.localdate():
            raise ValidationError('Start date cannot be in the past.')

        # Same "brand-new bookings only" reasoning as the start-date check above - a vehicle or
        # driver that was fine when a booking was created shouldn't retroactively invalidate that
        # booking just because either later goes out of service; it only stops accepting *new*
        # bookings from that point on. fleet.models.currently_free_vehicles/visible_vehicles
        # already exclude exactly this (is_available, lapsed insurance/inspection, driver away/
        # suspended/license-expired) from the public listing/sitemap - but that was a display-only
        # filter, never re-enforced here. Without this, a stale /fleet tab, a bookmarked vehicle
        # link, or a direct API request with a known vehicle id could still book (and get
        # confirmed, paid, and dispatched for) a vehicle with lapsed insurance or a failed
        # inspection, or default onto a driver who's away, suspended, or driving on an expired
        # license.
        if self.pk is None and self.vehicle_id:
            if not self.vehicle.is_available:
                raise ValidationError(f'{self.vehicle.name} is not currently available for booking.')
            if self.vehicle.is_insurance_expired:
                raise ValidationError(f"{self.vehicle.name} can't be booked - its insurance has expired.")
            if self.vehicle.is_inspection_expired:
                raise ValidationError(f"{self.vehicle.name} can't be booked - its inspection has expired.")
            if self.driver_id and (self.driver.is_away or not self.driver.is_active or self.driver.is_license_expired):
                raise ValidationError(f'{self.driver.full_name} is not currently available to be assigned a booking.')

        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError('End date cannot be before start date.')

        if self.service_type == ServiceType.SELF_DRIVE:
            if not self.vehicle.allow_self_drive:
                raise ValidationError(f'{self.vehicle.name} does not allow self-drive bookings.')
            if not self.customer_license_document:
                raise ValidationError('A driving license document is required for self-drive bookings.')
            if not self.customer_id_document:
                raise ValidationError('A national ID or passport copy is required for self-drive bookings.')

        if self.service_type == ServiceType.WITH_DRIVER:
            if not self.vehicle.allow_with_driver:
                raise ValidationError(f'{self.vehicle.name} does not allow bookings with a driver.')

        if self.protection_plan_id and self.service_type != ServiceType.SELF_DRIVE:
            raise ValidationError('A protection plan can only be added to a self-drive booking.')

        if not (self.vehicle_id and self.start_date and self.end_date):
            return

        conflicts = Booking.objects.filter(
            status__in=BLOCKING_BOOKING_STATUSES,
            start_date__lte=self.end_date,
            end_date__gte=self.start_date,
        ).exclude(pk=self.pk)

        if conflicts.filter(vehicle_id=self.vehicle_id).exists():
            raise ValidationError(
                f'{self.vehicle.name} is already booked for part of that date range. Please choose different dates.'
            )

        if self.driver_id and conflicts.filter(driver_id=self.driver_id).exists():
            raise ValidationError(
                f'{self.driver.full_name} is already assigned to another booking for part of that date range.'
            )

    @property
    def rental_days(self):
        return (self.end_date - self.start_date).days + 1

    def save(self, *args, **kwargs):
        # clean() (which also applies this) only ever runs against the throwaway validation
        # candidate the serializer builds - not the actual instance being persisted - so this
        # has to be re-applied here too for it to actually stick.
        self._apply_default_driver()
        if not self.total_amount:
            total = self.vehicle.price_per_day * self.rental_days
            if self.service_type == ServiceType.SELF_DRIVE:
                total = (total * (Decimal('100') + SELF_DRIVE_SURCHARGE_PERCENT) / Decimal('100')).quantize(Decimal('0.01'))
            if self.discount_code_id:
                self.discount_amount = self.discount_code.compute_discount(total)
                total -= self.discount_amount
            total, self.loyalty_discount_amount = self._apply_loyalty_discount(total)
            if self.protection_plan_id:
                self.protection_plan_amount = (
                    self.protection_plan.price_per_day * self.rental_days
                ).quantize(Decimal('0.01'))
                total += self.protection_plan_amount
            self.total_amount = total
        if self._state.adding and self.vehicle_id:
            from payments.pay_accounts import owner_pay_account

            self.pays_owner_directly = owner_pay_account(self.vehicle) is not None
        super().save(*args, **kwargs)

    def _apply_loyalty_discount(self, total):
        """The customer's own loyalty-tier discount (see accounts.LoyaltyTier), applied on top
        of whatever discount_code already took off - no code needed, just whichever tier their
        lifetime completed-trip count currently qualifies for. Returns (new_total, discount) so
        callers (save(), change_dates()) stay in charge of actually assigning both fields."""
        from accounts.services import get_loyalty_tier

        tier = get_loyalty_tier(self.user) if self.user_id else None
        if not tier or tier.discount_percent <= 0:
            return total, Decimal('0')
        discount = min((total * tier.discount_percent / Decimal('100')).quantize(Decimal('0.01')), total)
        return total - discount, discount

    @property
    def amount_paid(self):
        from payments.models import PaymentStatus

        total = self.payments.filter(status=PaymentStatus.SUCCESSFUL).aggregate(
            total=models.Sum('amount')
        )['total']
        return total or Decimal('0')

    @property
    def balance_due(self):
        return self.total_amount - self.amount_paid

    @property
    def deposit_amount(self):
        """The fixed target deposit (doesn't shrink as it gets paid off)."""
        return (self.total_amount * self.DEPOSIT_PERCENT / Decimal('100')).quantize(Decimal('0.01'))

    @property
    def is_deposit_paid(self):
        return self.amount_paid >= self.deposit_amount

    @property
    def bills_via_invoice(self):
        """True for a corporate-account booking - balance_due staying nonzero until an invoice
        eventually clears is expected, not something that should block the trip starting,
        completing, or paying its driver out. See corporate_account."""
        return self.corporate_account_id is not None

    @property
    def _has_payout_recipient(self):
        """Whether *someone* actually earns a cut of this with-driver booking - an individual
        driver-partner's own car (Vehicle.is_company_owned=False, no FleetPartner owner), or a
        FleetPartner-owned vehicle (regardless of who's assigned to drive it). A company-owned
        vehicle's assigned driver is an employee/operator, not an owner, so the full fare is
        SilverLake's - no payout at all."""
        if self.service_type != ServiceType.WITH_DRIVER or not self.vehicle_id:
            return False
        vehicle = self.vehicle
        if vehicle.owner_id:
            return True
        return not vehicle.is_company_owned and bool(self.driver_id)

    @property
    def _payout_fee_percent(self):
        """SilverLake's cut - the fixed platform rate for an individual driver-partner, or that
        specific FleetPartner's own negotiated rate. Zero (meaningless) when there's no payout
        recipient at all - callers should check _has_payout_recipient first, not rely on this
        alone, since a partner can legitimately negotiate a real 0% rate."""
        if not self._has_payout_recipient:
            return Decimal('0')
        return self.vehicle.owner.platform_fee_percent if self.vehicle.owner_id else self.PLATFORM_FEE_PERCENT

    @property
    def platform_fee_amount(self):
        """SilverLake's cut, taken from the payout - only meaningful when someone actually earns
        a cut of this booking (see _has_payout_recipient). Computed off the fare only
        (total_amount minus protection_plan_amount) - a protection plan is platform-only revenue,
        never shared with the driver-partner, so it never enters the payout base."""
        if not self._has_payout_recipient:
            return Decimal('0')
        payout_base = self.total_amount - self.protection_plan_amount
        return (payout_base * self._payout_fee_percent / Decimal('100')).quantize(Decimal('0.01'))

    @property
    def driver_payout_amount(self):
        """What's actually paid out, after the platform fee - to the driver-partner who owns the
        vehicle, or to the FleetPartner organization that does (see Booking._ensure_driver_payout
        for which). Zero unless someone earns a cut at all (see _has_payout_recipient) - note
        this can still be the full fare if a partner's own rate happens to be 0%. Computed off the
        fare only (total_amount minus protection_plan_amount) - see platform_fee_amount."""
        if not self._has_payout_recipient:
            return Decimal('0')
        payout_base = self.total_amount - self.protection_plan_amount
        return payout_base - self.platform_fee_amount

    @property
    def needs_attention(self):
        """Past its scheduled end date but still open - either nobody ever confirmed it
        started/ended, or it ended but couldn't auto-complete because it still owes money.
        Purely a nudge for admins to look into it; nothing ever resolves this automatically -
        only a human confirming what actually happened (or chasing an unpaid balance) should
        close a trip out."""
        return (
            self.status in (BookingStatus.CONFIRMED, BookingStatus.ONGOING)
            and self.end_date < timezone.localdate()
        )

    @property
    def acknowledgment_deadline(self):
        """When the assigned driver needs to have acknowledged this booking by. Fixed at
        booking-creation time (same-day-ness is judged against created_at's own date, not
        whatever "today" happens to be whenever this property is later evaluated) - a same-day
        pickup gets ACKNOWLEDGMENT_DEADLINE_SAME_DAY, anything booked further ahead gets the
        more relaxed ACKNOWLEDGMENT_DEADLINE_FUTURE. Measured from created_at rather than
        start_date itself, since that's the only anchor that works the same way regardless of
        how far off the pickup date is."""
        placed_on = timezone.localtime(self.created_at).date()
        threshold = ACKNOWLEDGMENT_DEADLINE_SAME_DAY if self.start_date == placed_on else ACKNOWLEDGMENT_DEADLINE_FUTURE
        return self.created_at + threshold

    @property
    def is_acknowledgment_overdue(self):
        """True once an online booking's driver-acknowledgment deadline has passed with no
        acknowledgment yet - see payments.scheduler's automated escalation sweep, which alerts
        staff once this is true. Never true for a walk-in booking (self-acknowledged at
        creation - see DriverOnsiteBookingCreateView) or once the driver has actually started
        the trip (they've clearly already engaged with it, acknowledgment button or not)."""
        return (
            self.driver_id is not None
            and self.driver_acknowledged_at is None
            and self.trip_started_at is None
            and self.status not in (BookingStatus.CANCELLED, BookingStatus.COMPLETED)
            and timezone.now() > self.acknowledgment_deadline
        )

    @property
    def customer_token_expires_at(self):
        """The no-login link built from customer_token (payment page + cash-payment dispute
        page - see payments.views.token_*) stops working after this date. Anchored to end_date
        rather than created_at, since the link has to stay live through the entire rental
        period regardless of how far in advance the booking was made, plus
        CUSTOMER_TOKEN_GRACE_PERIOD afterward so a customer can still settle a balance or
        dispute a cash payment shortly after the trip ends."""
        return self.end_date + CUSTOMER_TOKEN_GRACE_PERIOD

    @property
    def is_customer_token_expired(self):
        return timezone.localdate() > self.customer_token_expires_at

    @property
    def has_undeposited_cash(self):
        """True if any confirmed cash payment on this booking is still missing a matching
        Paybill deposit (see payments.services.log_cash_deposit) - the same gate
        AdminDriverPayoutViewSet.verify already enforces before a payout can be verified,
        reused here so a trip can't complete a step ahead of confirming SilverLake actually
        has the money, not just that the driver said the client paid them in cash."""
        from payments.models import PaymentMethod, PaymentStatus

        if self.pays_owner_directly:
            return False  # the cash is the car owner's - nothing to deposit with SilverLake
        return self.payments.filter(
            method=PaymentMethod.CASH, status=PaymentStatus.SUCCESSFUL, cash_deposit__isnull=True,
        ).exists()

    @property
    def trip_milestone_number(self):
        """This booking's own place in the customer's completed-trip history (1st, 2nd, 3rd...) -
        for a "this is your Nth trip" celebratory note on the receipt. None until the trip has
        actually completed, since that's the only point this can honestly be counted (matches
        accounts.services.get_completed_trip_count's own COMPLETED-only definition). Ties on the
        exact same trip_ended_at share a rank - an acceptable edge case for a purely
        celebratory number, not something anything financial depends on."""
        if self.status != BookingStatus.COMPLETED or not self.trip_ended_at:
            return None
        return Booking.objects.filter(
            user_id=self.user_id, status=BookingStatus.COMPLETED, trip_ended_at__lte=self.trip_ended_at,
        ).count()

    def start_trip(self):
        """Driver-confirmed: the vehicle has actually been handed over. Only valid once the
        deposit has landed (CONFIRMED) - a customer can't be mid-trip on a booking that was
        never paid for."""
        if self.status != BookingStatus.CONFIRMED:
            raise ValidationError(f'Cannot start a trip that is {self.get_status_display().lower()}.')
        self.status = BookingStatus.ONGOING
        self.trip_started_at = timezone.now()
        self.save(update_fields=['status', 'trip_started_at'])

    def end_trip(self):
        """Driver-confirmed: the vehicle has been physically returned. If the booking happens
        to already be fully paid at this point, completes it immediately - this is the one
        place it's actually safe to treat "fully paid" as "trip is done", because a human has
        just confirmed the car is back, not just that money arrived (money can land before the
        trip even starts). If there's still a balance due, the trip stays open with
        trip_ended_at recorded, and _complete_if_ended_and_paid() finishes the job later once
        the balance clears (see confirm_if_deposit_met)."""
        if self.status not in (BookingStatus.CONFIRMED, BookingStatus.ONGOING):
            raise ValidationError(f'Cannot end a trip that is {self.get_status_display().lower()}.')
        if not self.trip_ended_at:
            self.trip_ended_at = timezone.now()
            self.save(update_fields=['trip_ended_at'])
        self._complete_if_ended_and_paid()

    def _complete_if_ended_and_paid(self):
        """The only safe place a payment alone is allowed to complete a booking: the driver has
        already confirmed via end_trip() that the car is physically back, so a payment clearing
        the balance after that point really does mean the trip is over - not just that the
        customer happened to pay early. Called from end_trip() (in case it was already fully
        paid) and from confirm_if_deposit_met() (in case the balance only clears after the trip
        already ended).

        Also withheld while any cash payment on this booking is still undeposited
        (has_undeposited_cash) - the customer has genuinely paid (balance_due already reflects
        that), but "trip completed" is also the signal that triggers the review-invite email and
        marks the whole affair settled, so it waits for the driver to actually hand the cash over
        to SilverLake too, not just the client's word that they paid the driver. Silently defers
        rather than erroring, matching how a nonzero balance_due already defers this the same way
        - see DriverBookingCompleteView/AdminBookingViewSet.set_status for the user-facing 400
        this produces when someone tries to force completion directly instead.

        A corporate-account booking's balance_due stays nonzero until its invoice eventually
        clears, possibly weeks after the trip - waiting on that here would mean these trips
        never auto-complete at all, so this is the one case a nonzero balance doesn't hold
        things up (see bills_via_invoice)."""
        if self.status == BookingStatus.COMPLETED or not self.trip_ended_at:
            return
        if not self.bills_via_invoice and self.balance_due > 0:
            return
        if self.has_undeposited_cash:
            return
        self.status = BookingStatus.COMPLETED
        self.save(update_fields=['status'])
        self._ensure_driver_payout()

        from .emails import send_trip_completed_email

        send_trip_completed_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.TRIP_COMPLETED, f'Your trip {self.reference} is complete - leave a review!',
            user=self.user, link_path='/account/bookings',
        )

    def confirm_if_deposit_met(self):
        """Confirms the booking once the deposit lands (pending -> confirmed, one-time). The
        driver's payout is handled separately in _ensure_driver_payout, which only queues once
        the booking is fully paid - not just deposited - so call this again on every later
        payment too (e.g. the customer clearing the remaining balance afterwards): the
        confirmation part is a no-op the second time, but the payout check isn't.

        The assigned driver is notified separately, at booking creation rather than here - see
        BookingViewSet.perform_create - so they find out as soon as a customer books them, not
        only once a deposit happens to land."""
        if self.status == BookingStatus.CANCELLED:
            # An M-Pesa payment that was already in flight before the booking got cancelled can
            # still land here via the callback - never queue a payout for a trip that isn't
            # happening, and make sure the refund actually covers what's arrived since.
            self._reconcile_refund_after_late_payment()
            return

        if self.status == BookingStatus.PENDING and self.is_deposit_paid:
            self.status = BookingStatus.CONFIRMED
            self.save(update_fields=['status'])
            self._send_confirmation_email()
            self._send_confirmation_sms()
            self._award_referral_credit_if_first_booking()

            from notifications.models import NotificationEvent
            from notifications.services import notify

            notify(
                NotificationEvent.BOOKING_CONFIRMED, f'Your booking {self.reference} for {self.vehicle.name} is confirmed',
                user=self.user, link_path='/account/bookings',
            )

        self._ensure_driver_payout()
        self._complete_if_ended_and_paid()

    def _award_referral_credit_if_first_booking(self):
        """Only the referred customer's genuine first confirmed trip triggers a credit for
        whoever referred them - not every booking they ever make. accounts.award_referral_credit
        is itself idempotent per (referrer, referred user) pair too, so this check is a
        (cheaper) belt-and-braces guard, not the only thing preventing a double award."""
        already_confirmed_before = Booking.objects.filter(
            user_id=self.user_id, status__in=(BookingStatus.CONFIRMED, BookingStatus.ONGOING, BookingStatus.COMPLETED),
        ).exclude(pk=self.pk).exists()
        if already_confirmed_before:
            return
        from accounts.services import award_referral_credit
        award_referral_credit(self.user)

    def _owed_refund_amount(self):
        """The refund rule this specific cancellation used (see cancellation_full_refund) applied
        to whatever's actually been paid right now - shared by mark_cancelled (setting the
        refund for the first time) and _reconcile_refund_after_late_payment (a payment landing
        after cancellation has to be topped up by the same rule, not a freshly re-derived one)."""
        if self.cancellation_full_refund is False:
            return (self.amount_paid / Decimal('2')).quantize(Decimal('0.01'))
        return self.amount_paid

    def _notify_staff_refund_owed(self, refund):
        """Shared by every place a Refund first gets created (mark_cancelled,
        _reconcile_refund_after_late_payment, change_dates) - fires once, only when the Refund
        row is genuinely new, not when an existing PENDING one just has its amount bumped (that
        refund was already visible/known to staff; only its brand-new existence is worth an
        alert). Immediate, not on a delay - unlike an unconfirmed bank transfer (fine to sit for a
        few hours while staff check a statement), a customer being owed money is worth flagging
        right away, and refunds are manual by design (see Refund's own docstring) so nothing else
        would ever surface this otherwise."""
        from notifications.models import NotificationEvent
        from notifications.services import notify
        from payments.emails import send_refund_owed_staff_notification_email

        send_refund_owed_staff_notification_email(refund)
        notify(
            NotificationEvent.REFUND_OWED, f'KES {refund.amount:,.2f} refund owed for booking {self.reference}',
            organization=self.vehicle.owner, link_path='/admin/refunds',
        )

    def _reconcile_refund_after_late_payment(self):
        """A payment landing on an already-cancelled booking still needs to be accounted for -
        either bumps an existing pending Refund up to the real amount owed, or creates one if
        this is the first money that's shown up since cancellation. Never touches a refund
        that's already been issued - that's a manual reconciliation for admin at that point."""
        if self.amount_paid <= 0:
            return
        from payments.models import Refund, RefundStatus

        owed = self._owed_refund_amount()
        refund, created = Refund.objects.get_or_create(booking=self, defaults={'amount': owed})
        if created:
            self._notify_staff_refund_owed(refund)
        elif refund.status == RefundStatus.PENDING and refund.amount != owed:
            refund.amount = owed
            refund.save(update_fields=['amount'])

    def mark_cancelled(self, driver_at_fault=False):
        """Cancels the booking. If money had already been collected against it, this is the
        only place that flags it for a manual refund - there's no automated M-Pesa refund API
        wired up, so admin sends it back by hand and marks the Refund record issued once done.

        Refunds the full amount paid if the driver hadn't actually committed to the trip yet (no
        driver_acknowledged_at) or if staff attest the driver was at fault - went unavailable, or
        delayed without notice, through no fault of the client's (driver_at_fault=True; only
        staff should ever pass this, since a client cancelling themselves has no way to know why
        their driver went quiet). Otherwise - the client cancelling after the driver had already
        acknowledged and committed - only half the amount paid is refunded, since the driver's
        own time was already spent. Self-drive bookings have no driver-acknowledgment concept, so
        they always get a full refund.

        Also voids any driver payout that hadn't been paid out yet, since a cancelled trip
        shouldn't still owe the driver their cut."""
        if self.status in (BookingStatus.CANCELLED, BookingStatus.COMPLETED):
            raise ValidationError(f'Booking is already {self.get_status_display().lower()}.')

        full_refund = driver_at_fault or not self.driver_acknowledged_at
        self.status = BookingStatus.CANCELLED
        self.cancellation_full_refund = full_refund
        self.save(update_fields=['status', 'cancellation_full_refund'])

        if self.amount_paid > 0:
            from payments.models import Refund

            refund, created = Refund.objects.get_or_create(booking=self, defaults={'amount': self._owed_refund_amount()})
            if created:
                self._notify_staff_refund_owed(refund)

        if hasattr(self, 'driver_payout') and not self.driver_payout.is_paid:
            self.driver_payout.void()

        from .emails import send_booking_cancelled_email

        send_booking_cancelled_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.BOOKING_CANCELLED, f'Booking {self.reference} for {self.customer_name} was cancelled',
            organization=self.vehicle.owner, link_path='/admin/bookings',
        )
        if self.driver_id:
            notify(
                NotificationEvent.BOOKING_CANCELLED, f'Booking {self.reference} for {self.customer_name} was cancelled',
                driver=self.driver, link_path='/driver',
            )
        notify(
            NotificationEvent.BOOKING_CANCELLED, f'Your booking {self.reference} was cancelled',
            user=self.user, link_path='/account/bookings',
        )

        from .services import notify_waitlist_for_freed_dates

        notify_waitlist_for_freed_dates(self.vehicle, self.start_date, self.end_date)

    def change_dates(self, new_start_date, new_end_date):
        """Adjusts a PENDING or CONFIRMED booking's dates in place, instead of the customer
        having to cancel and rebook - which would trigger mark_cancelled's refund-percentage
        rules and a whole new deposit collection even for something as simple as shifting the
        same trip a few days later. Re-runs the exact same conflict check clean() applies at
        creation, and recomputes total_amount for the new range (Booking.save() only ever
        computes this once, on creation, so it has to be redone explicitly here).

        Never changes status - an extended trip (higher total) simply means a bigger balance is
        now due before pickup, same as always; nothing here un-confirms a booking just because
        the deposit no longer happens to cover 30% of the new, larger total. A shortened trip
        (lower total) that leaves the customer having overpaid becomes a real, honestly-owed
        Refund - not the "cancelling always refunds something" churn this method exists to
        avoid in the first place."""
        if self.status not in (BookingStatus.PENDING, BookingStatus.CONFIRMED):
            raise ValidationError(f'Cannot change dates on a booking that is {self.get_status_display().lower()}.')

        if new_end_date < new_start_date:
            raise ValidationError('End date cannot be before start date.')
        if new_start_date < timezone.localdate():
            raise ValidationError('Start date cannot be in the past.')

        conflicts = Booking.objects.filter(
            status__in=BLOCKING_BOOKING_STATUSES, start_date__lte=new_end_date, end_date__gte=new_start_date,
        ).exclude(pk=self.pk)
        if conflicts.filter(vehicle_id=self.vehicle_id).exists():
            raise ValidationError(
                f'{self.vehicle.name} is already booked for part of that date range. Please choose different dates.'
            )
        if self.driver_id and conflicts.filter(driver_id=self.driver_id).exists():
            raise ValidationError(
                f'{self.driver.full_name} is already assigned to another booking for part of that date range.'
            )

        old_start_date, old_end_date = self.start_date, self.end_date
        self.start_date = new_start_date
        self.end_date = new_end_date

        total = self.vehicle.price_per_day * self.rental_days
        if self.service_type == ServiceType.SELF_DRIVE:
            total = (total * (Decimal('100') + SELF_DRIVE_SURCHARGE_PERCENT) / Decimal('100')).quantize(Decimal('0.01'))
        if self.discount_code_id:
            self.discount_amount = self.discount_code.compute_discount(total)
            total -= self.discount_amount
        total, self.loyalty_discount_amount = self._apply_loyalty_discount(total)
        if self.protection_plan_id:
            self.protection_plan_amount = (
                self.protection_plan.price_per_day * self.rental_days
            ).quantize(Decimal('0.01'))
            total += self.protection_plan_amount
        self.total_amount = total
        self.save(update_fields=[
            'start_date', 'end_date', 'total_amount', 'discount_amount', 'loyalty_discount_amount',
            'protection_plan_amount',
        ])

        from payments.models import Refund, RefundStatus

        existing_refund = getattr(self, 'refund', None)
        excess = self.amount_paid - self.total_amount
        if excess > 0:
            refund, created = Refund.objects.get_or_create(booking=self, defaults={'amount': excess})
            if created:
                self._notify_staff_refund_owed(refund)
            elif refund.status == RefundStatus.PENDING and refund.amount != excess:
                refund.amount = excess
                refund.save(update_fields=['amount'])
        elif existing_refund and existing_refund.status == RefundStatus.PENDING:
            existing_refund.delete()

        from .emails import send_booking_dates_changed_email

        send_booking_dates_changed_email(self, old_start_date, old_end_date)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.BOOKING_DATES_CHANGED,
            f'Booking {self.reference} dates changed to {new_start_date:%d %b} - {new_end_date:%d %b}',
            user=self.user, link_path='/account/bookings',
        )
        notify(
            NotificationEvent.BOOKING_DATES_CHANGED, f'Booking {self.reference} for {self.customer_name} had its dates changed',
            organization=self.vehicle.owner, link_path='/admin/bookings',
        )

    def _send_confirmation_email(self):
        """Sends a booking confirmed email to the customer - and, when this trip was booked for
        someone else (the account holder's own email differs from the trip's own customer_email,
        e.g. booking a ride for a family member), a second copy to the account holder too, since
        they're the one who actually paid and should get their own confirmation of that. Swallowed
        silently on failure so a misconfigured SMTP server never blocks a successful booking."""
        try:
            from django.conf import settings

            from core.email_utils import send_branded_email

            service_label = 'Book with Driver' if self.service_type == ServiceType.WITH_DRIVER else 'Self Drive'
            base_context = {
                'booking_id': self.pk,
                'vehicle_name': self.vehicle.name,
                'service_type': service_label,
                'driver_name': self.driver.full_name if self.driver else None,
                'start_date': self.start_date.strftime('%d %b %Y'),
                'end_date': self.end_date.strftime('%d %b %Y'),
                'pickup_location': self.pickup_location,
                'total_amount': f'{self.total_amount:,.2f}',
                'amount_paid': f'{self.amount_paid:,.2f}',
                'balance_due': f'{self.balance_due:,.2f}',
                'bookings_url': f'{settings.FRONTEND_URL}/account/bookings',
            }
            subject = f'Booking Confirmed — SilverLake Car Rentals {self.reference}'

            if self.customer_email:
                send_branded_email(
                    subject=subject, template_name='emails/booking_confirmed.html',
                    context={**base_context, 'first_name': self.customer_name.split()[0]},
                    recipient_list=[self.customer_email],
                )

            if self.user.email and self.user.email != self.customer_email:
                send_branded_email(
                    subject=subject, template_name='emails/booking_confirmed.html',
                    context={
                        **base_context,
                        'first_name': self.user.first_name.split()[0] if self.user.first_name else 'there',
                        'booked_for_name': self.customer_name,
                    },
                    recipient_list=[self.user.email],
                )
        except Exception:
            pass  # Never crash a booking over email

    def confirm_corporate_account(self):
        """Called once, right after an admin creates this as a corporate-account booking (see
        core.views.AdminBookingViewSet.create_corporate) - already CONFIRMED at creation, no
        deposit to wait on, so this only handles the notification side: a purpose-built
        confirmation email that skips the "deposit received"/"balance due before pickup"
        wording that makes no sense here (payment arrives later via invoice, not upfront), the
        same SMS every other confirmed booking gets, and letting the assigned driver know
        exactly like an online customer's own booking would."""
        from .emails import send_corporate_account_confirmed_email

        send_corporate_account_confirmed_email(self)
        self._send_confirmation_sms()

        from notifications.models import NotificationEvent
        from notifications.services import notify

        if self.driver_id:
            from .emails import send_driver_booking_notification, send_driver_booking_sms

            send_driver_booking_notification(self)
            send_driver_booking_sms(self)
            notify(
                NotificationEvent.DRIVER_BOOKED,
                f'{self.customer_name} booked you for {self.vehicle.name} - {self.rental_days} day(s)',
                driver=self.driver, link_path='/driver',
            )

        notify(
            NotificationEvent.BOOKING_CREATED,
            f'{self.vehicle.name} booked (corporate account: {self.corporate_account.name}) '
            f'for {self.rental_days} day(s)',
            organization=self.vehicle.owner, link_path='/admin/bookings',
        )

    def _send_confirmation_sms(self):
        """SMS companion to _send_confirmation_email() above - same trigger, same swallow-on-
        failure rule. customer_phone is required at booking creation (unlike customer_email,
        which can be blank for a driver-created walk-up booking), so this only ever no-ops if
        the SMS gateway itself isn't configured/reachable."""
        try:
            from notifications.sms import send_sms

            send_sms(
                self.customer_phone,
                f'Hi {self.customer_name.split()[0]}, your SilverLake booking {self.reference} for '
                f'{self.vehicle.name} ({self.start_date.strftime("%d %b")} - '
                f'{self.end_date.strftime("%d %b")}) is confirmed. Balance due: '
                f'KES {self.balance_due:,.2f}.',
            )
        except Exception:
            pass  # Never crash a booking over SMS

    def _ensure_driver_payout(self):
        """Records what's owed once the booking is fully paid - not merely deposited, since the
        payout is calculated on the whole trip value and shouldn't be queued while the business
        has only actually collected a fraction of that (e.g. just the 30% deposit). Owed to the
        driver-partner who owns the vehicle, or to the FleetPartner organization that does (see
        _has_payout_recipient) - money for either currently still lands in SilverLake's own
        Paybill regardless (no per-partner routing is wired up), so this is the same kind of "we
        owe you, staff disburse by hand" record either way. Doesn't pay anyone - staff mark
        DriverPayout.is_paid once the money has actually been sent out. If any of the payments
        behind this were self-reported cash or card (no independent gateway confirming either,
        unlike M-Pesa), the payout is flagged for admin to verify before it can be paid out.

        A corporate-account booking's driver is paid out once the trip completes regardless of
        balance_due (see _complete_if_ended_and_paid) - the invoice can take weeks or months to
        clear, and a driver-partner shouldn't wait that long to be paid for a trip they've
        already done (see bills_via_invoice)."""
        if self.driver_payout_amount <= 0:
            return
        if self.pays_owner_directly:
            # The owner already holds the money - SilverLake bills its fee instead.
            return
        if not self.bills_via_invoice and self.balance_due > 0:
            return
        from payments.models import DriverPayout, PaymentMethod, PaymentStatus

        has_offline_payment = self.payments.filter(
            status=PaymentStatus.SUCCESSFUL, method__in=(PaymentMethod.CASH, PaymentMethod.CARD),
        ).exists()

        defaults = {'amount': self.driver_payout_amount, 'needs_verification': has_offline_payment}
        if self.vehicle.owner_id:
            defaults['organization_id'] = self.vehicle.owner_id
        else:
            defaults['driver_id'] = self.driver_id

        DriverPayout.objects.get_or_create(booking=self, defaults=defaults)


class WaitlistEntry(models.Model):
    """A customer's request to be emailed the moment a specific vehicle opens up for a date
    range that's currently blocked by another booking - see
    bookings.services.notify_waitlist_for_freed_dates, called from Booking.mark_cancelled().
    Purely advisory: it's a heads-up, not a hold - whoever actually books first once notified
    still wins, same as any other vehicle."""

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='waitlist_entries')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='waitlist_entries')
    start_date = models.DateField()
    end_date = models.DateField()
    # Set the first time notify_waitlist_for_freed_dates finds this range genuinely free - a
    # one-shot notification. Left null forever if the vehicle simply never frees up in time.
    notified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['vehicle', 'user', 'start_date', 'end_date'], name='unique_waitlist_entry',
            ),
        ]


class ConditionReportType(models.TextChoices):
    PICKUP = 'pickup', 'Pickup'
    RETURN = 'return', 'Return'


class FuelLevel(models.TextChoices):
    EMPTY = 'empty', 'Empty'
    QUARTER = 'quarter', '1/4'
    HALF = 'half', '1/2'
    THREE_QUARTERS = 'three_quarters', '3/4'
    FULL = 'full', 'Full'


class VehicleConditionReport(models.Model):
    """A driver's (or admin's) record of the vehicle's condition at pickup or return - odometer,
    fuel level, notes, and photos (see VehicleConditionPhoto) - existing purely as evidence if a
    damage dispute comes up later. Optional, never required to Start/End Trip
    (Booking.start_trip/end_trip): a self-drive or admin-driven completion may have no driver
    physically present to fill one in, and forcing it would add friction to what's otherwise a
    one-click action for every other trip too. Internal only - never exposed to the customer
    (BookingSerializer doesn't include this at all)."""

    booking = models.ForeignKey(
        'bookings.Booking', on_delete=models.CASCADE, related_name='condition_reports',
    )
    report_type = models.CharField(max_length=10, choices=ConditionReportType.choices)
    mileage = models.PositiveIntegerField(null=True, blank=True, help_text='Odometer reading, km')
    fuel_level = models.CharField(max_length=20, choices=FuelLevel.choices, blank=True)
    notes = models.TextField(blank=True, help_text='Existing damage, scratches, anything worth noting')
    # Null when logged by an admin rather than the assigned driver - mirrors
    # fleet.VehicleServiceRecord.logged_by exactly.
    logged_by = models.ForeignKey(Driver, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(fields=['booking', 'report_type'], name='one_report_per_type_per_booking'),
        ]

    def __str__(self):
        return f'{self.get_report_type_display()} report - booking {booking_reference(self.booking_id)}'


class VehicleConditionPhoto(models.Model):
    report = models.ForeignKey(VehicleConditionReport, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='bookings/condition/', validators=[validate_file_size])
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if self.image and not self.image._committed:
            optimize_image(self.image)
        super().save(*args, **kwargs)
