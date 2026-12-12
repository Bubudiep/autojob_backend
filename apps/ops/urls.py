from django.urls import path

from . import views

urlpatterns = [
    path("status/", views.StatusView.as_view(), name="ops-status"),
    path("services/<str:name>/<str:action>/", views.ServiceActionView.as_view(), name="ops-service"),
    path("repos/", views.ReposView.as_view(), name="ops-repos"),
    path("repos/<str:name>/deploy/", views.DeployView.as_view(), name="ops-deploy"),
    path("actions/", views.ActionListView.as_view(), name="ops-actions"),
    path("actions/<int:pk>/", views.ActionDetailView.as_view(), name="ops-action"),
    path("logs/", views.LogView.as_view(), name="ops-logs"),
]
