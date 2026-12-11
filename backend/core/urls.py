from django.conf import settings
from django.contrib.auth import views as auth_views
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from . import views


class ThrottledTokenView(TokenObtainPairView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

router = DefaultRouter()
router.register("buyers", views.BuyerViewSet)
router.register("invoices", views.InvoiceViewSet)
router.register("payments", views.PaymentViewSet)
router.register("bank-transactions", views.BankTransactionViewSet)
router.register("followups", views.FollowUpViewSet)

# Built React frontend owns the web routes in production; the legacy
# Django-template UI serves in dev/CI where frontend/dist is absent.
if getattr(settings, "SERVE_SPA", False):
    web_urlpatterns = [
        path("", views.spa_index, name="landing"),
        path("login", views.spa_index, name="login"),
        path("app/", views.spa_index, name="dashboard"),
        path("app/<path:rest>", views.spa_index, name="spa_app"),
    ]
else:
    web_urlpatterns = [
        path("", views.landing, name="landing"),
        path("login/", auth_views.LoginView.as_view(
            template_name="core/login.html"), name="login"),
        path("app/", views.dashboard, name="dashboard"),
        path("app/invoices/", views.invoice_list, name="invoices"),
        path("app/invoices/<int:pk>/", views.invoice_detail,
             name="invoice_detail"),
        path("app/extract/", views.extract_page, name="extract"),
        path("app/review/", views.review_queue, name="review"),
        path("app/reconciliation/", views.reconciliation,
             name="reconciliation"),
        path("app/followups/", views.followups, name="followups"),
        path("app/buyers/", views.buyers_page, name="buyers"),
    ]

urlpatterns = web_urlpatterns + [
    path("logout/", auth_views.LogoutView.as_view(next_page="landing"),
         name="logout"),
    path("api/health/", views.health, name="health"),
    path("api/dashboard/", views.dashboard_api, name="dashboard_api"),
    path("api/buyer-risk/", views.buyer_risk_api, name="buyer_risk_api"),
    path("api/webhooks/payment/", views.payment_webhook,
         name="payment_webhook"),
    path("api/auth/token/", ThrottledTokenView.as_view(), name="token"),
    path("api/auth/token/refresh/", TokenRefreshView.as_view(),
         name="token_refresh"),
    path("api/admin/overview/", views.admin_overview, name="admin_overview"),
    path("api/admin/members/", views.admin_members, name="admin_members"),
    path("api/admin/members/<int:pk>/role/", views.admin_member_role,
         name="admin_member_role"),
    path("api/admin/audit-logs/", views.admin_audit_logs,
         name="admin_audit_logs"),
    path("api/admin/system/", views.admin_system, name="admin_system"),
    path("api/", include(router.urls)),
]
