from rest_framework import permissions, viewsets
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.audit import log_admin_action
from core.permissions import IsPlatformSuperAdmin

from .models import DiscountCode
from .serializers import AdminDiscountCodeSerializer
from .services import DiscountCodeError, find_active_code


class AdminDiscountCodeViewSet(viewsets.ModelViewSet):
    """Lets a SilverLake superadmin generate and manage single-use booking discount codes - not
    delegated to a FleetPartner's own org-admin (see IsPlatformSuperAdmin), since a code
    discounts SilverLake's own platform-wide total_amount (and, downstream, whichever
    partner/driver happens to get booked), not something scoped to one partner's own fleet."""

    serializer_class = AdminDiscountCodeSerializer
    permission_classes = [IsPlatformSuperAdmin]
    queryset = DiscountCode.objects.select_related('created_by', 'redeemed_booking')

    def perform_create(self, serializer):
        discount_code = serializer.save(created_by=self.request.user)
        log_admin_action(self.request, 'discountcode.create', discount_code, detail=discount_code.code)

    def perform_update(self, serializer):
        discount_code = serializer.save()
        log_admin_action(self.request, 'discountcode.update', discount_code, detail=discount_code.code)

    def perform_destroy(self, instance):
        log_admin_action(self.request, 'discountcode.delete', instance, detail=instance.code)
        instance.delete()


class CheckDiscountCodeView(APIView):
    """POST {code} -> the code's type and value, so the booking form can show the saving before
    the customer confirms. Only looks the code up: it is claimed for real (single-use) when the
    booking is created, so a code that is valid now can still be used by someone else first.

    Signed-in customers only (booking needs an account anyway), and rate-limited per user so
    the endpoint can't be used to guess codes."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'discount-check'

    def post(self, request):
        code_str = str(request.data.get('code', '')).strip()
        if not code_str:
            return Response({'detail': 'Enter a discount code.'}, status=400)
        if len(code_str) > 20:
            return Response({'detail': 'This discount code is invalid, inactive, or has already been used.'}, status=400)
        try:
            code = find_active_code(code_str)
        except DiscountCodeError as exc:
            return Response({'detail': str(exc)}, status=400)
        return Response({'code': code.code, 'discount_type': code.discount_type, 'value': str(code.value)})
