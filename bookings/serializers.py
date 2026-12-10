from copy import copy

from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import serializers

from core.models import CorporateAccount
from core.validators import validate_kenyan_phone_number
from discounts.models import DiscountCode
from discounts.services import DiscountCodeError, find_active_code, reserve_code
from drivers.models import Driver
from fleet.models import Vehicle
from payments.models import PaymentMethod, PaymentStatus
from reviews.serializers import ReviewSerializer

from .models import (
    Booking,
    ProtectionPlan,
    ServiceType,
    VehicleConditionPhoto,
    VehicleConditionReport,
    WaitlistEntry,
)

# Fields Booking.clean() actually looks at - kept in sync with the validation logic there.
CLEAN_RELEVANT_FIELDS = (
    'vehicle', 'driver', 'start_date', 'end_date', 'service_type',
    'customer_license_document', 'customer_id_document', 'protection_plan',
)


class ProtectionPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProtectionPlan
        fields = ['id', 'name', 'price_per_day', 'excess_reduction_description', 'order']


class BookingSerializer(serializers.ModelSerializer):
    amount_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    balance_due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    payment_destination = serializers.SerializerMethodField()
    deposit_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    is_deposit_paid = serializers.BooleanField(read_only=True)
    needs_attention = serializers.BooleanField(read_only=True)
    acknowledgment_deadline = serializers.DateTimeField(read_only=True)
    is_acknowledgment_overdue = serializers.BooleanField(read_only=True)
    vehicle_name = serializers.SerializerMethodField()
    driver_name = serializers.SerializerMethodField()
    review = serializers.SerializerMethodField()
    pending_payments = serializers.SerializerMethodField()
    pending_cash_deposits = serializers.SerializerMethodField()
    # Write-only: a customer optionally types a discount code (see discounts.DiscountCode) at
    # booking time - it's applied and consumed inside create() below, never exposed as the raw
    # FK. discount_code_display/discount_amount (both read-only) show what actually got applied.
    discount_code = serializers.CharField(write_only=True, required=False, allow_blank=True, max_length=20)
    discount_code_display = serializers.SerializerMethodField()
    protection_plan = serializers.PrimaryKeyRelatedField(
        queryset=ProtectionPlan.objects.filter(is_active=True), required=False, allow_null=True,
    )
    protection_plan_name = serializers.CharField(source='protection_plan.name', read_only=True, default=None)
    corporate_account_name = serializers.CharField(source='corporate_account.name', read_only=True, default=None)
    # None until the trip is actually completed (see Booking.trip_milestone_number) - a "this was
    # your 3rd trip" note on the confirmation screen once it's done.
    trip_milestone_number = serializers.IntegerField(read_only=True)
    # Exposed so the customer/staff viewing their own booking can build the same no-login
    # /pay/<token>/ and /pay/<token>/receipt/ links (see payments.views.token_*) to share
    # themselves - safe to show here since only the booking's own owner or staff already
    # scoped to it (see BookingViewSet.get_queryset/AdminBookingViewSet.get_queryset) ever
    # sees this serializer's output for a given booking in the first place.

    class Meta:
        model = Booking
        fields = [
            'id', 'vehicle', 'vehicle_name', 'driver', 'driver_name', 'service_type', 'source',
            'customer_name', 'customer_phone', 'customer_email',
            'pickup_location', 'pickup_lat', 'pickup_lng',
            'dropoff_location', 'dropoff_lat', 'dropoff_lng',
            'start_date', 'end_date',
            'customer_license_number', 'customer_license_document', 'customer_id_document',
            'total_amount', 'amount_paid', 'balance_due', 'deposit_amount', 'is_deposit_paid',
            'discount_code', 'discount_code_display', 'discount_amount', 'loyalty_discount_amount',
            'protection_plan', 'protection_plan_name', 'protection_plan_amount',
            'status', 'notes', 'review', 'created_at', 'driver_acknowledged_at',
            'trip_started_at', 'trip_ended_at', 'needs_attention', 'acknowledgment_deadline',
            'is_acknowledgment_overdue', 'pending_payments',
            'pending_cash_deposits', 'last_balance_reminder_at',
            'corporate_account', 'corporate_account_name', 'corporate_account_reference',
            'trip_milestone_number', 'customer_token', 'pays_owner_directly', 'payment_destination',
        ]
        read_only_fields = [
            'status', 'source', 'total_amount', 'discount_amount', 'loyalty_discount_amount', 'created_at',
            'driver_acknowledged_at', 'trip_started_at', 'trip_ended_at', 'protection_plan_amount',
            'last_balance_reminder_at', 'corporate_account', 'corporate_account_reference', 'customer_token',
        ]

    def get_vehicle_name(self, obj):
        return obj.vehicle.name if obj.vehicle else '—'

    def get_payment_destination(self, obj):
        # Where this booking's money goes - the car owner's own account when it pays them
        # directly, otherwise SilverLake's (see payments.pay_accounts).
        from payments.pay_accounts import booking_destination

        return booking_destination(obj).as_dict() if obj.vehicle_id else None

    def get_driver_name(self, obj):
        return obj.driver.full_name if obj.driver else None

    def get_discount_code_display(self, obj):
        return obj.discount_code.code if obj.discount_code_id else None

    def get_review(self, obj):
        review = getattr(obj, 'review', None)
        # context must be passed through - without it, ReviewSerializer's photo field (a plain
        # ImageField) has no request to build an absolute URI from and just returns the raw
        # relative /media/... path, which 404s from the frontend's own origin.
        return ReviewSerializer(review, context=self.context).data if review else None

    def get_pending_payments(self, obj):
        # Cash/card payments the client has declared but the driver hasn't yet confirmed actually
        # receiving, or a bank transfer awaiting staff confirmation (see
        # payments.services.declare_offline_payment) - surfaced so the Driver Portal can prompt
        # for confirmation (cash/card) and so the booking's own payment step can show "already
        # declared, awaiting confirmation" instead of letting the same payment be declared twice.
        payments = obj.payments.filter(
            method__in=(PaymentMethod.CASH, PaymentMethod.CARD, PaymentMethod.BANK_TRANSFER),
            status=PaymentStatus.PENDING,
        )
        return [
            {'id': p.id, 'method': p.method, 'amount': p.amount, 'note': p.note, 'created_at': p.created_at}
            for p in payments
        ]

    def get_pending_cash_deposits(self, obj):
        # Confirmed cash payments the assigned driver has collected but not yet deposited to the
        # company Paybill - surfaced so the Driver Portal can prompt for the deposit, and so a
        # payout can't quietly get verified while one of these is still outstanding.
        if obj.pays_owner_directly:
            return []  # the cash is the car owner's - nothing to deposit with SilverLake
        payments = obj.payments.filter(
            method=PaymentMethod.CASH, status=PaymentStatus.SUCCESSFUL, cash_deposit__isnull=True,
        )
        return [
            {'id': p.id, 'amount': p.amount, 'created_at': p.created_at}
            for p in payments
        ]

    def validate(self, attrs):
        # Delegate to Booking.clean() so the same date-order/vehicle/driver-conflict/self-drive-
        # document rules apply here and in the Django admin (which calls clean() via its
        # ModelForm, but never runs this DRF serializer).
        if self.instance is not None:
            candidate = copy(self.instance)
            for field in CLEAN_RELEVANT_FIELDS:
                if field in attrs:
                    setattr(candidate, field, attrs[field])
        else:
            candidate = Booking(**{field: attrs.get(field) for field in CLEAN_RELEVANT_FIELDS})

        try:
            candidate.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)

        discount_code = attrs.get('discount_code')
        if discount_code:
            if self.instance is not None:
                # Only ever applied at creation, when total_amount is first computed (see
                # Booking.save()) - an existing booking's total can't retroactively pick up a
                # code applied after the fact through this same general-purpose update endpoint.
                raise serializers.ValidationError(
                    {'discount_code': 'A discount code can only be applied when creating a booking.'}
                )
            # A cheap, friendly pre-check - not itself a reservation (see find_active_code's own
            # docstring). The actual single-use guarantee happens atomically in create() below.
            try:
                find_active_code(discount_code)
            except DiscountCodeError as exc:
                raise serializers.ValidationError({'discount_code': str(exc)})

        if self.instance is not None and 'protection_plan' in attrs:
            if attrs['protection_plan'] != self.instance.protection_plan:
                raise serializers.ValidationError(
                    {'protection_plan': 'A protection plan can only be selected when creating a booking.'}
                )

        return attrs

    def create(self, validated_data):
        discount_code_str = (validated_data.pop('discount_code', '') or '').strip()
        discount_code_obj = None
        if discount_code_str:
            try:
                discount_code_obj = reserve_code(discount_code_str)
            except DiscountCodeError as exc:
                raise serializers.ValidationError({'discount_code': str(exc)})

        booking = Booking(**validated_data)
        if discount_code_obj:
            booking.discount_code = discount_code_obj
        booking.save()

        if discount_code_obj:
            DiscountCode.objects.filter(pk=discount_code_obj.pk).update(
                redeemed_booking=booking, redeemed_at=timezone.now(),
            )

        return booking


class CustomerBookingSerializer(BookingSerializer):
    """BookingSerializer, but with `driver` locked read-only - used by the customer-facing
    BookingViewSet (bookings.views), never by core.views.AdminBookingViewSet (superadmin-only
    for updates, and where an admin legitimately does need to reassign a driver).

    Booking._apply_default_driver already assigns the vehicle's own driver automatically, and
    the booking form has no driver field at all (see its docstring: "the public booking flow
    never lets a customer pick a driver directly"). Without this, that was only a frontend
    convention, not an API guarantee - a request built by hand could still set/reassign `driver`
    to any id on a vehicle it has nothing to do with, which would misdirect that driver's
    notifications and, once the booking is paid out, misdirect the actual payout too (see
    Booking._ensure_driver_payout, which pays out to whoever `driver` points at)."""

    class Meta(BookingSerializer.Meta):
        read_only_fields = BookingSerializer.Meta.read_only_fields + ['driver']


class DriverOnsiteBookingSerializer(serializers.Serializer):
    """A driver creating a booking on the spot for a walk-up client who won't be registering
    or logging in themselves. Always with_driver (it's the driver's own vehicle, in person),
    so none of the self-drive document fields apply."""

    vehicle = serializers.PrimaryKeyRelatedField(queryset=Vehicle.objects.all())
    customer_name = serializers.CharField(max_length=100)
    customer_phone = serializers.CharField(max_length=20, validators=[validate_kenyan_phone_number])
    customer_email = serializers.EmailField(required=False, allow_blank=True, default='')
    pickup_location = serializers.CharField(max_length=200)
    dropoff_location = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_vehicle(self, vehicle):
        driver = self.context['driver']
        if vehicle.driver_id != driver.id:
            raise serializers.ValidationError("You can only book one of your own vehicles.")
        return vehicle

    def validate(self, attrs):
        driver = self.context['driver']
        candidate = Booking(
            vehicle=attrs['vehicle'], driver=driver, service_type=ServiceType.WITH_DRIVER,
            start_date=attrs['start_date'], end_date=attrs['end_date'],
        )
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return attrs


class AdminCorporateBookingSerializer(serializers.Serializer):
    """An admin creating a booking on behalf of a registered corporate account (see
    core.models.CorporateAccount) - mirrors DriverOnsiteBookingSerializer's plain-Serializer +
    Booking.clean() reuse, but with an explicit driver choice (an admin can assign any of the
    vehicle's eligible drivers, not just their own) and a corporate_account FK plus its own
    (optional) reference, since the account's own name already identifies the payer."""

    vehicle = serializers.PrimaryKeyRelatedField(queryset=Vehicle.objects.all())
    driver = serializers.PrimaryKeyRelatedField(queryset=Driver.objects.all(), required=False, allow_null=True)
    service_type = serializers.ChoiceField(choices=ServiceType.choices, default=ServiceType.WITH_DRIVER)
    customer_name = serializers.CharField(max_length=100)
    customer_phone = serializers.CharField(max_length=20, validators=[validate_kenyan_phone_number])
    customer_email = serializers.EmailField(required=False, allow_blank=True, default='')
    pickup_location = serializers.CharField(max_length=200)
    dropoff_location = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    corporate_account = serializers.PrimaryKeyRelatedField(queryset=CorporateAccount.objects.filter(is_active=True))
    corporate_account_reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    notes = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, attrs):
        candidate = Booking(
            vehicle=attrs['vehicle'], driver=attrs.get('driver'), service_type=attrs['service_type'],
            start_date=attrs['start_date'], end_date=attrs['end_date'],
        )
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return attrs


class AdminDirectBookingSerializer(serializers.Serializer):
    """An admin/support-staff member creating a booking on behalf of a customer they're dealing
    with directly - e.g. a phone/WhatsApp inquiry that hasn't gone through a specific driver and
    isn't a registered corporate account either. Same shape as AdminCorporateBookingSerializer
    minus the corporate_account fields - see AdminBookingViewSet.create_direct for what happens
    with it (immediate confirmation, no-login payment link, same as the driver on-site flow)."""

    vehicle = serializers.PrimaryKeyRelatedField(queryset=Vehicle.objects.all())
    driver = serializers.PrimaryKeyRelatedField(queryset=Driver.objects.all(), required=False, allow_null=True)
    service_type = serializers.ChoiceField(choices=ServiceType.choices, default=ServiceType.WITH_DRIVER)
    customer_name = serializers.CharField(max_length=100)
    customer_phone = serializers.CharField(max_length=20, validators=[validate_kenyan_phone_number])
    customer_email = serializers.EmailField(required=False, allow_blank=True, default='')
    pickup_location = serializers.CharField(max_length=200)
    dropoff_location = serializers.CharField(max_length=200, required=False, allow_blank=True, default='')
    start_date = serializers.DateField()
    end_date = serializers.DateField()
    notes = serializers.CharField(required=False, allow_blank=True, default='')

    def validate(self, attrs):
        candidate = Booking(
            vehicle=attrs['vehicle'], driver=attrs.get('driver'), service_type=attrs['service_type'],
            start_date=attrs['start_date'], end_date=attrs['end_date'],
        )
        try:
            candidate.clean()
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages)
        return attrs


class WaitlistEntrySerializer(serializers.ModelSerializer):
    vehicle_name = serializers.CharField(source='vehicle.name', read_only=True)
    vehicle_image = serializers.SerializerMethodField()

    class Meta:
        model = WaitlistEntry
        fields = ['id', 'vehicle', 'vehicle_name', 'vehicle_image', 'start_date', 'end_date', 'notified_at', 'created_at']
        read_only_fields = ['id', 'vehicle_name', 'vehicle_image', 'notified_at', 'created_at']

    def get_vehicle_image(self, entry):
        if not entry.vehicle.image:
            return None
        request = self.context.get('request')
        url = entry.vehicle.image.url
        return request.build_absolute_uri(url) if request else url


class VehicleConditionPhotoSerializer(serializers.ModelSerializer):
    class Meta:
        model = VehicleConditionPhoto
        fields = ['id', 'image']


class VehicleConditionReportSerializer(serializers.ModelSerializer):
    """Internal-only - never wired into BookingSerializer/the customer-facing booking API. See
    VehicleConditionReport's own docstring for why."""

    logged_by_name = serializers.CharField(source='logged_by.full_name', read_only=True, default=None)
    photos = VehicleConditionPhotoSerializer(many=True, read_only=True)

    class Meta:
        model = VehicleConditionReport
        fields = [
            'id', 'booking', 'report_type', 'mileage', 'fuel_level', 'notes',
            'logged_by_name', 'photos', 'created_at',
        ]
        read_only_fields = ['created_at']
