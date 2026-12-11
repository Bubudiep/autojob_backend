from django.contrib import admin
from django.urls import include, path

from apps.accounts.forms import CompanyLoginView, PlatformLoginView
from apps.accounts.views import SeparatedAuthorizationView
from apps.core.views import health

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/login/", CompanyLoginView.as_view(), name="login"),
    path("accounts/admin-login/", PlatformLoginView.as_view(), name="platform-login"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("o/authorize/", SeparatedAuthorizationView.as_view(), name="authorize"),
    path("o/", include("oauth2_provider.urls", namespace="oauth2_provider")),
    path("api/health/", health, name="health"),
    path("api/", include("apps.accounts.urls")),
    path("api/", include("apps.companies.urls")),
    path("api/console/", include("apps.console.urls")),
    path("api/", include("apps.modules.urls")),
    path("api/", include("apps.backup.urls")),
    path("api/", include("apps.api.urls")),
]
