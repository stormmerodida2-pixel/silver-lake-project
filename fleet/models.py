from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from core.images import optimize_image
from core.validators import validate_kenyan_phone_number, validate_kra_pin

from .validators import validate_document_content, validate_file_size

DOCUMENT_EXTENSIONS = FileExtensionValidator(['pdf', 'jpg', 'jpeg', 'png'])


class VehicleCategory(models.Model):
    """A fleet type (e.g. Executive SUV). Admin-managed so new categories can be added from
    the dashboard instead of requiring a code change - used to be a fixed enum."""

    name = models.CharField(max_length=50, unique=True)
    slug = models.SlugField(max_length=60, unique=True, blank=True)
    order = models.PositiveSmallIntegerField(default=0, help_text='Lower numbers show first')
    is_active = models.BooleanField(
        default=True,
        help_text='Uncheck to stop offering this type for new vehicles/applications, without '
                   'deleting it or affecting vehicles that already use it.',
    )

    class Meta:
        ordering = ['order', 'name']
        verbose_name_plural = 'vehicle categories'

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


class FleetPartner(models.Model):
    """A company (or eventually an individual) that has registered its own fleet with
    SilverLake - distinct from an individual driver-partner (drivers.Driver), since one
    FleetPartner can own many vehicles, possibly driven by different people who aren't
    necessarily the owner themselves. Two ways money can flow:
    - The partner has set where they get paid (payments.PayAccount, `pay_account`): new bookings
      on their cars pay them directly (Booking.pays_owner_directly) - M-Pesa prompts go to their
      own Paybill/bank/Till using the platform's Daraja keys, never their own credentials - and
      SilverLake bills platform_fee_percent back monthly. Collecting that fee is SilverLake's
      risk in this mode (decided with the owner of the business 2026-12-10, reversing the earlier
      everything-through-SilverLake rule of fleet/migrations 0014/0015).
    - No account set: every client payment goes through SilverLake's own account, SilverLake keeps
      platform_fee_percent and pays the rest back via DriverPayout (organization set instead of
      driver) to payout_phone_number - see PLATFORM_OVERVIEW.md §6-7."""

    name = models.CharField(max_length=150)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=20, blank=True, validators=[validate_kenyan_phone_number])
    payout_phone_number = models.CharField(
        max_length=20, blank=True, validators=[validate_kenyan_phone_number],
        help_text="M-Pesa number this partner's own share of a payout is sent to - kept "
                   "separate from contact_phone so a general contact number is never mistaken "
                   "for a real money destination.",
    )
    # Printed on SilverLake's KRA eTIMS invoice for its platform fees.
    kra_pin = models.CharField('KRA PIN', max_length=11, blank=True, validators=[validate_kra_pin])

    platform_fee_percent = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal('10'),
        help_text="SilverLake's cut of this partner's bookings, owed back by the partner.",
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Vehicle(models.Model):
    name = models.CharField(max_length=100, help_text='e.g. Toyota Prado TZG')
    category = models.ForeignKey(VehicleCategory, on_delete=models.PROTECT, related_name='vehicles')
    tagline = models.CharField(max_length=150, blank=True, help_text='e.g. Luxury - Power - Prestige')
    passenger_capacity = models.PositiveSmallIntegerField()
    price_per_day = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='fleet/', blank=True, null=True)
    is_available = models.BooleanField(default=True)
    allow_self_drive = models.BooleanField(default=True)
    allow_with_driver = models.BooleanField(default=True)

    insurance_provider = models.CharField(max_length=100, blank=True)
    insurance_policy_number = models.CharField(max_length=50, blank=True)
    insurance_expiry_date = models.DateField(null=True, blank=True)
    insurance_document = models.FileField(
        upload_to='fleet/insurance/', blank=True, null=True,
        validators=[DOCUMENT_EXTENSIONS, validate_file_size, validate_document_content],
        help_text='Insurance certificate, max 5MB',
    )
    inspection_expiry_date = models.DateField(
        null=True, blank=True, help_text='NTSA inspection sticker expiry',
    )

    # Each holds the specific expiry date a warning/lapse email was last sent for - not a
    # boolean or a plain timestamp - so renewing the document (which changes
    # insurance_expiry_date/inspection_expiry_date to a new value) automatically makes the
    # vehicle eligible for a fresh warning again next sweep tick, with no separate reset step
    # needed. See fleet.services.warn_expiring_vehicle_documents.
    insurance_expiry_warned_for = models.DateField(null=True, blank=True)
    insurance_expired_notified_for = models.DateField(null=True, blank=True)
    inspection_expiry_warned_for = models.DateField(null=True, blank=True)
    inspection_expired_notified_for = models.DateField(null=True, blank=True)

    # The driver-partner who owns/drives this car, if it came from the driver-onboarding
    # or driver-submitted-vehicle flow. Company-owned fleet vehicles leave this blank - but see
    # is_company_owned below, since `driver` alone is also set for a company vehicle that just
    # has an employee assigned to drive it, which is a different case ownership-wise.
    driver = models.ForeignKey(
        'drivers.Driver', null=True, blank=True, on_delete=models.SET_NULL, related_name='vehicles',
    )

    # Set automatically to False by DriverApplication.approve()/VehicleSubmission.approve() - a
    # driver-partner's own submitted car is never company-owned. Defaults True for anything
    # admin adds directly via Admin -> Fleet. Drives whether a with-driver booking on this
    # vehicle creates a driver payout at all (see Booking.driver_payout_amount) - a company
    # vehicle's assigned driver is an employee/operator, not an owner, so there's no payout to
    # them; the full fare is SilverLake's. Existing vehicles created before this field existed
    # all default to True on migration and were NOT re-classified - if any of them are actually
    # driver-owned, that needs fixing by hand in Admin -> Fleet, since there's no reliable way to
    # infer it retroactively (both cases just had `driver` set, indistinguishably, until now).
    is_company_owned = models.BooleanField(
        default=True,
        help_text='Uncheck if this vehicle is owned by its assigned driver, not by SilverLake - '
                   'affects whether a with-driver booking on it creates a driver payout.',
    )
    # A registered fleet-owning company - a different ownership case from an individual
    # driver-partner (see FleetPartner docstring). Null means either company-owned
    # (is_company_owned=True) or an individual driver-partner's own car (is_company_owned=False,
    # owned by `driver` above) - mutually exclusive in practice, not enforced at the DB level.
    # PROTECT, not SET_NULL: losing this silently would make the vehicle indistinguishable from
    # an individually driver-owned one (both would read owner=None, is_company_owned=False),
    # misattributing payout economics - a partner with vehicles on file has to have those
    # reassigned first, not just get deleted out from under them.
    owner = models.ForeignKey(
        FleetPartner, null=True, blank=True, on_delete=models.PROTECT, related_name='vehicles',
    )

    # Last-known GPS position, reported by whichever driver has an active trip in this vehicle
    # (see bookings.views.DriverBookingLocationView) - not a location history, just the latest
    # fix, so admins can see roughly where a vehicle is right now on the fleet map.
    last_location_lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    last_location_lng = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    last_location_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # _committed is False only for a file freshly assigned this request, not yet written to
        # storage - guards against re-optimizing an already-processed existing image on every
        # unrelated save of this row (e.g. toggling is_available).
        if self.image and not self.image._committed:
            optimize_image(self.image)
        super().save(*args, **kwargs)

    @property
    def is_insurance_expired(self):
        return bool(self.insurance_expiry_date and self.insurance_expiry_date < timezone.now().date())

    @property
    def is_inspection_expired(self):
        return bool(self.inspection_expiry_date and self.inspection_expiry_date < timezone.now().date())

    # No mileage/odometer tracking anywhere in the app, so "due" is purely time-based off the
    # last logged VehicleServiceRecord - or off when the vehicle went live, if it's never been
    # serviced at all.
    SERVICE_DUE_INTERVAL_DAYS = 90

    # Same self-healing pattern as insurance/inspection above - holds the specific
    # service_due_date a warning/overdue email was last sent for, not a boolean or a plain
    # timestamp. Logging a new VehicleServiceRecord shifts service_due_date forward, so these
    # naturally stop matching and the vehicle becomes eligible for a fresh warning again, with
    # no separate reset step needed. See fleet.services.warn_due_vehicle_service.
    service_due_warned_for = models.DateField(null=True, blank=True)
    service_overdue_notified_for = models.DateField(null=True, blank=True)

    @property
    def service_due_date(self):
        records = list(self.service_records.all())  # ordered -service_date, uses prefetch cache if present
        baseline = records[0].service_date if records else self.created_at.date()
        return baseline + timedelta(days=self.SERVICE_DUE_INTERVAL_DAYS)

    @property
    def is_service_due(self):
        return timezone.now().date() >= self.service_due_date

    def _document_responsible_party(self):
        """Who's actually on the hook for renewing this vehicle's insurance/inspection - mirrors
        the ownership model documented on is_company_owned/owner above: a FleetPartner-owned
        vehicle goes to that partner's own contact, an individually driver-owned vehicle goes to
        that driver, and a company-owned vehicle (SilverLake's own, or just an employee/operator
        assigned to drive it) has nobody external to notify - it's staff's own responsibility.
        Returns (email, name, driver-or-None) - the driver is returned separately so a caller can
        also fire an in-app driver-portal notification, not just an email."""
        if self.owner_id:
            return self.owner.contact_email, self.owner.name, None
        if not self.is_company_owned and self.driver_id:
            return self.driver.email, self.driver.full_name, self.driver
        return '', '', None


def visible_vehicles():
    """Vehicles whose /fleet/<id> detail page actually resolves right now, applying the exact
    same exclusions as VehicleViewSet.get_queryset() (currently booked, lapsed insurance/
    inspection, driver away/suspended/license-expired) - shared so the two can never drift
    apart, since the sitemap in particular must never link to a URL that 404s. Imports
    bookings.models lazily to avoid a circular import (bookings.models imports fleet.models at
    module level)."""
    from datetime import date

    from bookings.models import BLOCKING_BOOKING_STATUSES, Booking

    today = date.today()
    currently_booked_ids = Booking.objects.filter(
        status__in=BLOCKING_BOOKING_STATUSES,
        start_date__lte=today,
        end_date__gte=today,
    ).values_list('vehicle_id', flat=True)

    # An owner paid directly who hasn't paid an overdue platform-fee invoice has their cars
    # hidden until they do (unless a platform admin ticked keep_listed) - see
    # payments.platform_fees.overdue_owner_ids.
    from payments.platform_fees import overdue_owner_ids

    overdue_orgs, overdue_drivers = overdue_owner_ids(today)

    return (
        Vehicle.objects.filter(is_available=True)
        .exclude(owner_id__in=overdue_orgs)
        .exclude(models.Q(driver_id__in=overdue_drivers) & models.Q(is_company_owned=False))
        .exclude(id__in=currently_booked_ids)
        .exclude(insurance_expiry_date__lt=today)
        .exclude(inspection_expiry_date__lt=today)
        .exclude(driver__is_away=True)
        .exclude(driver__is_active=False)
        # A vehicle with no driver assigned has nothing to exclude on here - `lt` against a
        # NULL license_expiry_date never matches in SQL, so this is a no-op for those rows,
        # same null-safety as the insurance/inspection excludes above.
        .exclude(driver__license_expiry_date__lt=today)
    )


class VehicleImage(models.Model):
    """Additional gallery photos for a vehicle, beyond its primary `image`."""

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='gallery_images')
    image = models.ImageField(upload_to='fleet/gallery/')
    caption = models.CharField(max_length=150, blank=True)
    order = models.PositiveSmallIntegerField(default=0, help_text='Lower numbers show first')

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.vehicle.name} photo #{self.pk}'

    def save(self, *args, **kwargs):
        if self.image and not self.image._committed:
            optimize_image(self.image)
        super().save(*args, **kwargs)


class VehicleServiceRecord(models.Model):
    """A logged service/maintenance event for a vehicle - a running history, not just a single
    'last serviced' date, so admins can see everything ever done to a vehicle. A driver-partner
    logs these for their own vehicle from the Driver Portal; admins can log one for any vehicle
    (e.g. company-owned fleet cars, which have no owning driver to log it themselves)."""

    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='service_records')
    service_date = models.DateField()
    notes = models.CharField(max_length=255, blank=True, help_text='e.g. "Oil change + filter"')
    # Null if logged by an admin rather than a driver-partner.
    logged_by = models.ForeignKey(
        'drivers.Driver', null=True, blank=True, on_delete=models.SET_NULL, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-service_date', '-created_at']

    def __str__(self):
        return f'{self.vehicle.name} serviced {self.service_date}'


class VehicleSubmissionStatus(models.TextChoices):
    PENDING = 'pending', 'Pending'
    APPROVED = 'approved', 'Approved'
    REJECTED = 'rejected', 'Rejected'


class VehicleSubmission(models.Model):
    """A car a driver-partner has added themselves via the driver portal - stays pending
    until an admin approves it, at which point a real Vehicle record is created."""

    driver = models.ForeignKey('drivers.Driver', on_delete=models.CASCADE, related_name='vehicle_submissions')

    name = models.CharField(max_length=100)
    category = models.ForeignKey(VehicleCategory, on_delete=models.PROTECT, related_name='vehicle_submissions')
    tagline = models.CharField(max_length=150, blank=True)
    description = models.TextField(blank=True)
    passenger_capacity = models.PositiveSmallIntegerField()
    price_per_day = models.DecimalField(max_digits=10, decimal_places=2)
    logbook_document = models.FileField(
        upload_to='vehicle_submissions/logbooks/',
        validators=[DOCUMENT_EXTENSIONS, validate_file_size, validate_document_content],
        help_text='Proof of ownership/registration, max 5MB',
    )

    status = models.CharField(max_length=10, choices=VehicleSubmissionStatus.choices, default=VehicleSubmissionStatus.PENDING)
    review_notes = models.TextField(blank=True)
    created_vehicle = models.ForeignKey(Vehicle, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} ({self.driver.full_name}, {self.status})'

    def approve(self):
        if self.status == VehicleSubmissionStatus.APPROVED:
            return

        photos = list(self.photos.all())
        self.created_vehicle = Vehicle.objects.create(
            name=self.name,
            category=self.category,
            tagline=self.tagline,
            description=self.description,
            passenger_capacity=self.passenger_capacity,
            price_per_day=self.price_per_day,
            image=photos[0].image if photos else None,
            is_available=True,
            allow_self_drive=False,
            allow_with_driver=True,
            driver=self.driver,
            is_company_owned=False,
        )
        for photo in photos[1:]:
            VehicleImage.objects.create(vehicle=self.created_vehicle, image=photo.image, order=photo.order)

        self.status = VehicleSubmissionStatus.APPROVED
        self.reviewed_at = timezone.now()
        self.save()

        from drivers.emails import send_vehicle_submission_approved_email

        send_vehicle_submission_approved_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.VEHICLE_SUBMISSION_APPROVED, f'Your {self.name} submission is now live',
            driver=self.driver, link_path='/driver',
        )

    def reject(self, notes=''):
        self.status = VehicleSubmissionStatus.REJECTED
        if notes:
            self.review_notes = notes
        self.reviewed_at = timezone.now()
        self.save()

        from drivers.emails import send_vehicle_submission_rejected_email

        send_vehicle_submission_rejected_email(self)

        from notifications.models import NotificationEvent
        from notifications.services import notify

        notify(
            NotificationEvent.VEHICLE_SUBMISSION_REJECTED, f'Your {self.name} submission was not approved',
            driver=self.driver, link_path='/driver',
        )


class VehicleSubmissionPhoto(models.Model):
    """One of at least two photos a driver must provide when submitting a car for review."""

    submission = models.ForeignKey(VehicleSubmission, on_delete=models.CASCADE, related_name='photos')
    image = models.ImageField(upload_to='vehicle_submissions/photos/', validators=[validate_file_size])
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.submission.name} photo #{self.pk}'

    def save(self, *args, **kwargs):
        if self.image and not self.image._committed:
            optimize_image(self.image)
        super().save(*args, **kwargs)


class FavoriteVehicle(models.Model):
    """A customer bookmarking a vehicle for later - purely a browsing convenience, no effect on
    bookings/availability/pricing. Deliberately no is_staff restriction here (unlike most of
    this app) - a driver or admin browsing the public site as a logged-in user can favorite too,
    same as any other customer account would."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='favorite_vehicles')
    vehicle = models.ForeignKey(Vehicle, on_delete=models.CASCADE, related_name='favorited_by')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['user', 'vehicle'], name='unique_favorite_per_user_vehicle'),
        ]

    def __str__(self):
        return f'{self.user} favorited {self.vehicle.name}'
