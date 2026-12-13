from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import AdminDiscountCodeViewSet, CheckDiscountCodeView

router = DefaultRouter()
router.register('admin/discounts', AdminDiscountCodeViewSet, basename='admin-discount')

urlpatterns = [
    path('discounts/check/', CheckDiscountCodeView.as_view(), name='discount-check'),
    *router.urls,
]
