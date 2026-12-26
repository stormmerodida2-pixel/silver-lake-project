from django.urls import path
from rest_framework.routers import DefaultRouter

from .daraja_views import AdminMpesaSettingsView, AdminMpesaTestConnectionView, AdminMpesaTestPromptView
from .etims_views import (
    AdminEtimsInitializeView,
    AdminEtimsInvoiceActionView,
    AdminEtimsInvoiceListView,
    AdminEtimsSettingsView,
)
from .invoice_views import (
    AdminInvoiceViewSet,
    public_invoice_detail,
    public_invoice_pay,
    public_invoice_payment_status,
    public_invoice_pdf,
)
from .pay_account_views import AdminPayAccountView, DriverPayAccountView
from .platform_fee_views import AdminPlatformFeeViewSet, DriverPlatformFeeViewSet
from .views import (
    PaymentViewSet,
    declare_bank_transfer,
    mpesa_b2c_result,
    mpesa_callback,
    payment_config,
    redeem_credit,
    stk_push,
    token_declare_bank_transfer_payment,
    token_declare_cash_payment,
    token_dispute_payment,
    token_payment_detail,
    token_payment_status,
    token_receipt,
    token_stk_push,
)

router = DefaultRouter()
router.register('payments', PaymentViewSet, basename='payment')
router.register('admin/invoices', AdminInvoiceViewSet, basename='admin-invoice')
router.register('admin/platform-fees', AdminPlatformFeeViewSet, basename='admin-platform-fee')
router.register('driver/platform-fees', DriverPlatformFeeViewSet, basename='driver-platform-fee')

urlpatterns = router.urls + [
    path('payments/mpesa/stk-push/', stk_push, name='mpesa-stk-push'),
    path('payment-config/', payment_config, name='payment-config'),
    path('payments/bank-transfer/declare/', declare_bank_transfer, name='declare-bank-transfer'),
    path('payments/referral-credit/redeem/', redeem_credit, name='redeem-referral-credit'),
    path('payments/mpesa/callback/<str:secret>/', mpesa_callback, name='mpesa-callback'),
    path('payments/mpesa/b2c-result/<str:secret>/', mpesa_b2c_result, name='mpesa-b2c-result'),
    path('pay/<uuid:token>/', token_payment_detail, name='token-payment-detail'),
    path('pay/<uuid:token>/receipt/', token_receipt, name='token-receipt'),
    path('pay/<uuid:token>/stk-push/', token_stk_push, name='token-stk-push'),
    path('pay/<uuid:token>/declare-cash/', token_declare_cash_payment, name='token-declare-cash'),
    path(
        'pay/<uuid:token>/declare-bank-transfer/', token_declare_bank_transfer_payment,
        name='token-declare-bank-transfer',
    ),
    path('pay/<uuid:token>/payments/<int:payment_id>/', token_payment_status, name='token-payment-status'),
    path('pay/<uuid:token>/payments/<int:payment_id>/dispute/', token_dispute_payment, name='token-dispute-payment'),
    path('admin/mpesa-settings/', AdminMpesaSettingsView.as_view(), name='admin-mpesa-settings'),
    path('admin/pay-account/', AdminPayAccountView.as_view(), name='admin-pay-account'),
    path('driver/pay-account/', DriverPayAccountView.as_view(), name='driver-pay-account'),
    path(
        'admin/mpesa-settings/test-connection/', AdminMpesaTestConnectionView.as_view(),
        name='admin-mpesa-test-connection',
    ),
    path('admin/mpesa-settings/test-prompt/', AdminMpesaTestPromptView.as_view(), name='admin-mpesa-test-prompt'),
    path('admin/etims/', AdminEtimsSettingsView.as_view(), name='admin-etims-settings'),
    path('admin/etims/initialize/', AdminEtimsInitializeView.as_view(), name='admin-etims-initialize'),
    path('admin/etims/invoices/', AdminEtimsInvoiceListView.as_view(), name='admin-etims-invoices'),
    path(
        'admin/etims/invoices/<int:pk>/<str:action>/', AdminEtimsInvoiceActionView.as_view(),
        name='admin-etims-invoice-action',
    ),
    path('invoices/<uuid:token>/', public_invoice_detail, name='public-invoice-detail'),
    path('invoices/<uuid:token>/pay/', public_invoice_pay, name='public-invoice-pay'),
    path('invoices/<uuid:token>/pdf/', public_invoice_pdf, name='public-invoice-pdf'),
    path(
        'invoices/<uuid:token>/payments/<int:payment_id>/', public_invoice_payment_status,
        name='public-invoice-payment-status',
    ),
]
