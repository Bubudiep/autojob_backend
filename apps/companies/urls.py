from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import CompanyFileViewSet, PublicBrandingView, PublicCompanyView

router = DefaultRouter()
router.register("files", CompanyFileViewSet, basename="company-file")

urlpatterns = [
    path("public/companies/<slug:code>/", PublicCompanyView.as_view(), name="public-company"),
    path(
        "public/companies/<slug:code>/<str:kind>/",
        PublicBrandingView.as_view(),
        name="public-company-branding",
    ),
    *router.urls,
]
