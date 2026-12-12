from django.urls import path

from .views import (
    AdminAccessExchangeView,
    ChangePasswordView,
    CompanyTokenLoginView,
    MeAvatarView,
    MeView,
    PlatformTokenLoginView,
)

urlpatterns = [
    path("me/", MeView.as_view(), name="me"),
    path("me/avatar/", MeAvatarView.as_view(), name="me-avatar"),
    path("me/change-password/", ChangePasswordView.as_view(), name="change-password"),
    path("public/platform-login/", PlatformTokenLoginView.as_view(), name="platform-token-login"),
    path("public/company-login/", CompanyTokenLoginView.as_view(), name="company-token-login"),
    path("public/admin-access/", AdminAccessExchangeView.as_view(), name="admin-access-exchange"),
]
