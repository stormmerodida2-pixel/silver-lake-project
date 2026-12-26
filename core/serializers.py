from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from accounts.models import CustomerProfile, LoyaltyTier, ReferralSettings
from bookings.models import ProtectionPlan
from core.validators import validate_kenyan_phone_number
from drivers.models import Driver
from drivers.serializers import VehicleSubmissionPhotoSerializer
from fleet.models import FleetPartner, Vehicle, VehicleCategory, VehicleSubmission
from fleet.serializers import VehicleImageSerializer, VehicleServiceRecordSerializer
from payments.models import DriverPayout, Refund
from reviews.models import Review

from .models import AuditLog, ClientErrorReport, CorporateAccount

User = get_user_model()


class AdminUserSerializer(serializers.ModelSerializer):
    phone_number = serializers.SerializerMethodField()
    bookings_count = serializers.IntegerField(source='bookings.count', read_only=True)
    organization_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id', 'first_name', 'last_name', 'email', 'phone_number',
            'is_active', 'is_staff', 'is_superuser', 'organization_name', 'date_joined', 'bookings_count',
        ]
        read_only_fields = ['email', 'date_joined', 'organization_name']

    def get_phone_number(self, user):
        profile = getattr(user, 'customer_profile', None)
        return profile.phone_number if profile else ''

    def get_organization_name(self, user):
        # None for a genuine SilverLake platform account - see core.models.StaffOrganization.
        staff_org = getattr(user, 'staff_organization', None)
        return staff_org.organization.name if staff_org else None

    def validate(self, attrs):
        request = self.context.get('request')
        if request and self.instance and self.instance == request.user:
            if attrs.get('is_superuser') is False or attrs.get('is_staff') is False:
                raise serializers.ValidationError("You can't remove your own admin access.")
        # phone_number isn't a real field on this serializer (it actually lives on
        # CustomerProfile, not User - see get_phone_number/update below), so it never goes
        # through DRF's own field validation pipeline the way a declared field would.
        phone_number = self.initial_data.get('phone_number')
        if phone_number:
            validate_kenyan_phone_number(phone_number)
        return attrs

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)
        phone_number = self.initial_data.get('phone_number')
        if phone_number is not None:
            CustomerProfile.objects.update_or_create(
                user=instance, defaults={'phone_number': phone_number}
            )
        return instance


class AdminCreateUserSerializer(serializers.Serializer):
    """Used by admins to directly create a new customer account (active immediately)."""

    full_name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    phone_number = serializers.CharField(max_length=20, required=False, allow_blank=True, validators=[validate_kenyan_phone_number])
    password = serializers.CharField(write_only=True, validators=[validate_password])

    def validate_email(self, value):
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError('An account with this email already exists.')
        return value

    def create(self, validated_data):
        first_name, _, last_name = validated_data['full_name'].partition(' ')
        user = User.objects.create_user(
            username=validated_data['email'],
            email=validated_data['email'],
            first_name=first_name,
            last_name=last_name,
            password=validated_data['password'],
            is_active=True,  # Admin-created accounts skip email verification
        )
        CustomerProfile.objects.create(
            user=user,
            phone_number=validated_data.get('phone_number', ''),
        )
        return user


class AdminDriverSerializer(serializers.ModelSerializer):
    has_portal_account = serializers.BooleanField(source='user_id', read_only=True)
    # The actual login account id (None if has_portal_account is False) - lets the admin
    # dashboard impersonate this driver's own portal session without a second lookup.
    user_id = serializers.IntegerField(read_only=True, allow_null=True)
    is_license_expired = serializers.BooleanField(read_only=True)

    class Meta:
        model = Driver
        fields = [
            'id', 'full_name', 'photo', 'email', 'phone_number',
            'years_of_experience', 'bio', 'rating', 'is_active', 'cash_payments_enabled',
            'is_away', 'away_reason', 'suspension_reason', 'has_portal_account', 'created_at',
            'user_id', 'license_number', 'license_expiry_date', 'is_license_expired',
        ]
        read_only_fields = ['is_away', 'away_reason', 'suspension_reason', 'created_at']


class AdminVehicleSubmissionSerializer(serializers.ModelSerializer):
    driver_name = serializers.CharField(source='driver.full_name', read_only=True)
    category = serializers.SlugRelatedField(slug_field='slug', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)
    photos = VehicleSubmissionPhotoSerializer(many=True, read_only=True)

    class Meta:
        model = VehicleSubmission
        fields = [
            'id', 'driver', 'driver_name', 'name', 'category', 'category_name', 'tagline', 'description',
            'passenger_capacity', 'price_per_day', 'photos', 'logbook_document',
            'status', 'review_notes', 'created_at',
        ]
        read_only_fields = ['driver', 'status', 'created_at']


class AdminDriverPayoutSerializer(serializers.ModelSerializer):
    driver_name = serializers.SerializerMethodField()
    organization_name = serializers.SerializerMethodField()
    booking_id = serializers.IntegerField(source='booking.id', read_only=True)
    customer_name = serializers.CharField(source='booking.customer_name', read_only=True)
    # Payouts are only ever created once a booking is fully paid (see Booking._ensure_driver_payout),
    # but surfacing these anyway gives admin a direct way to double-check that before disbursing -
    # e.g. if a booking's payment status were ever adjusted after the payout was already queued.
    booking_total_amount = serializers.DecimalField(source='booking.total_amount', max_digits=10, decimal_places=2, read_only=True)
    booking_amount_paid = serializers.DecimalField(source='booking.amount_paid', max_digits=10, decimal_places=2, read_only=True)
    booking_balance_due = serializers.DecimalField(source='booking.balance_due', max_digits=10, decimal_places=2, read_only=True)
    has_disputed_payment = serializers.SerializerMethodField()
    has_undeposited_cash = serializers.SerializerMethodField()
    # The number a "Disburse via M-Pesa" action would send to - lets the frontend decide whether
    # to even show that button (see payments.services.initiate_payout_disbursement, which
    # re-validates this itself regardless; this is purely for UI, not a security boundary).
    recipient_phone_number = serializers.SerializerMethodField()
    reference_reused = serializers.SerializerMethodField()

    class Meta:
        model = DriverPayout
        fields = [
            'id', 'driver', 'driver_name', 'organization', 'organization_name', 'booking_id', 'customer_name',
            'booking_total_amount', 'booking_amount_paid', 'booking_balance_due',
            'amount', 'is_paid', 'paid_at', 'payout_reference', 'reference_reused', 'notes',
            'needs_verification', 'is_verified', 'verification_note', 'verified_at',
            'has_disputed_payment', 'has_undeposited_cash', 'recipient_phone_number',
            'b2c_conversation_id', 'b2c_failed_at', 'created_at',
        ]
        read_only_fields = [
            'driver', 'organization', 'amount', 'paid_at', 'needs_verification', 'is_verified',
            'verification_note', 'verified_at', 'b2c_conversation_id', 'b2c_failed_at', 'created_at',
        ]

    def get_driver_name(self, obj):
        return obj.driver.full_name if obj.driver_id else None

    def get_organization_name(self, obj):
        return obj.organization.name if obj.organization_id else None

    def get_recipient_phone_number(self, obj):
        return obj.driver.phone_number if obj.driver_id else obj.organization.payout_phone_number

    def get_has_disputed_payment(self, obj):
        return obj.booking.payments.filter(is_disputed=True).exists()

    def get_has_undeposited_cash(self, obj):
        return obj.booking.has_undeposited_cash

    def get_reference_reused(self, obj):
        # A soft, staff-facing flag only - never a hard rejection at mark-paid time (see
        # payments.serializers.PaymentSerializer.get_reference_reused for the equivalent on
        # incoming bank transfers). Staff type this reference themselves after actually sending
        # the payout, so unlike a short customer-typed reference, a duplicate here is more likely
        # a real mistake (e.g. accidentally reusing a stale clipboard value for a second payout)
        # than a coincidental collision - still surfaced as a warning rather than blocked, since
        # an automated check can't rule out a genuinely repeated reference some other way.
        if not obj.payout_reference:
            return False
        return DriverPayout.objects.filter(payout_reference=obj.payout_reference).exclude(pk=obj.pk).exists()


class AdminAuditLogSerializer(serializers.ModelSerializer):
    actor_email = serializers.SerializerMethodField()
    organization_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditLog
        fields = ['id', 'actor_email', 'action', 'target_repr', 'detail', 'organization_name', 'created_at']

    def get_actor_email(self, obj):
        return obj.actor.email if obj.actor_id else None

    def get_organization_name(self, obj):
        return obj.organization.name if obj.organization_id else None


class AdminClientErrorReportSerializer(serializers.ModelSerializer):
    user_email = serializers.SerializerMethodField()
    source_display = serializers.CharField(source='get_source_display', read_only=True)

    class Meta:
        model = ClientErrorReport
        fields = ['id', 'source', 'source_display', 'user_email', 'message', 'stack', 'url', 'user_agent', 'created_at']

    def get_user_email(self, obj):
        return obj.user.email if obj.user_id else None


class AdminRefundSerializer(serializers.ModelSerializer):
    booking_id = serializers.IntegerField(source='booking.id', read_only=True)
    customer_name = serializers.CharField(source='booking.customer_name', read_only=True)
    # The number a "Disburse via M-Pesa" action would send to - see
    # payments.services.initiate_refund_disbursement, which re-validates this itself regardless;
    # this is purely for UI, not a security boundary.
    recipient_phone_number = serializers.CharField(source='booking.customer_phone', read_only=True)
    reference_reused = serializers.SerializerMethodField()
    # The booking paid the car's owner directly, so the owner sends this refund (see
    # payments.services.initiate_refund_disbursement) - the UI hides "Disburse via M-Pesa".
    owed_by_owner = serializers.BooleanField(read_only=True)
    owner_name = serializers.SerializerMethodField()

    class Meta:
        model = Refund
        fields = [
            'id', 'booking_id', 'customer_name', 'amount', 'status',
            'reference', 'reference_reused', 'notes', 'issued_at', 'created_at',
            'recipient_phone_number', 'b2c_conversation_id', 'b2c_failed_at', 'owed_by_owner', 'owner_name',
        ]
        read_only_fields = [
            'amount', 'status', 'issued_at', 'created_at', 'b2c_conversation_id', 'b2c_failed_at',
        ]

    def get_owner_name(self, obj):
        if not obj.owed_by_owner:
            return None
        from payments.pay_accounts import owner_of

        _, owner = owner_of(obj.booking.vehicle)
        return getattr(owner, 'name', None) or getattr(owner, 'full_name', None)

    def get_reference_reused(self, obj):
        # Same soft, staff-facing flag as DriverPayout's own (see
        # AdminDriverPayoutSerializer.get_reference_reused) - never a hard rejection at
        # mark-issued time.
        if not obj.reference:
            return False
        return Refund.objects.filter(reference=obj.reference).exclude(pk=obj.pk).exists()


class AdminFleetPartnerSerializer(serializers.ModelSerializer):
    vehicle_count = serializers.IntegerField(source='vehicles.count', read_only=True)

    class Meta:
        model = FleetPartner
        fields = [
            'id', 'name', 'contact_email', 'contact_phone', 'payout_phone_number', 'kra_pin',
            'platform_fee_percent', 'is_active', 'vehicle_count', 'created_at',
        ]
        read_only_fields = ['created_at']


class AdminVehicleSerializer(serializers.ModelSerializer):
    is_insurance_expired = serializers.BooleanField(read_only=True)
    is_inspection_expired = serializers.BooleanField(read_only=True)
    is_service_due = serializers.BooleanField(read_only=True)
    driver_name = serializers.SerializerMethodField()
    driver = serializers.PrimaryKeyRelatedField(
        queryset=Driver.objects.filter(is_active=True), allow_null=True, required=False,
    )
    owner_name = serializers.CharField(source='owner.name', read_only=True, default=None)
    owner = serializers.PrimaryKeyRelatedField(
        queryset=FleetPartner.objects.filter(is_active=True), allow_null=True, required=False,
    )
    category = serializers.SlugRelatedField(slug_field='slug', queryset=VehicleCategory.objects.all())
    category_name = serializers.CharField(source='category.name', read_only=True)
    gallery_images = VehicleImageSerializer(many=True, read_only=True)
    service_records = VehicleServiceRecordSerializer(many=True, read_only=True)

    class Meta:
        model = Vehicle
        fields = [
            'id', 'name', 'category', 'category_name', 'tagline', 'passenger_capacity',
            'price_per_day', 'description', 'image', 'gallery_images', 'is_available',
            'allow_self_drive', 'allow_with_driver', 'driver', 'driver_name',
            'is_company_owned', 'owner', 'owner_name',
            'insurance_provider', 'insurance_policy_number', 'insurance_expiry_date',
            'inspection_expiry_date',
            'is_insurance_expired', 'is_inspection_expired',
            'last_location_lat', 'last_location_lng', 'last_location_at',
            'service_records', 'is_service_due',
            'created_at',
        ]
        read_only_fields = [
            'created_at', 'is_insurance_expired', 'is_inspection_expired',
            'last_location_lat', 'last_location_lng', 'last_location_at',
        ]

    def get_driver_name(self, obj):
        return obj.driver.full_name if obj.driver_id else None


class AdminReviewSerializer(serializers.ModelSerializer):
    driver_name = serializers.SerializerMethodField()
    booking_id = serializers.SerializerMethodField()

    class Meta:
        model = Review
        fields = [
            'id', 'customer_name', 'rating', 'comment', 'photo', 'driver_name', 'booking_id', 'is_approved',
            'created_at',
        ]
        read_only_fields = ['created_at']

    def get_driver_name(self, obj):
        return obj.driver.full_name if obj.driver_id else None

    def get_booking_id(self, obj):
        return obj.booking_id


class AdminReferralSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReferralSettings
        fields = ['credit_amount', 'updated_at']
        read_only_fields = ['updated_at']

    def validate_credit_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError('Must be greater than zero.')
        return value


class AdminLoyaltyTierSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoyaltyTier
        fields = ['id', 'name', 'min_completed_trips', 'discount_percent', 'created_at']
        read_only_fields = ['created_at']

    def validate_discount_percent(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError('Must be between 0 and 100.')
        return value


class AdminProtectionPlanSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProtectionPlan
        fields = ['id', 'name', 'price_per_day', 'excess_reduction_description', 'is_active', 'order', 'created_at']
        read_only_fields = ['created_at']

    def validate_price_per_day(self, value):
        if value <= 0:
            raise serializers.ValidationError('Must be greater than zero.')
        return value


class AdminCorporateAccountSerializer(serializers.ModelSerializer):
    booking_count = serializers.IntegerField(source='bookings.count', read_only=True)

    class Meta:
        model = CorporateAccount
        fields = ['id', 'name', 'contact_email', 'contact_phone', 'kra_pin', 'is_active', 'booking_count', 'created_at']
        read_only_fields = ['created_at']
