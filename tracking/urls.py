from django.urls import include, path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("dashboard/<str:asset>", views.dashboard_asset, name="dashboard-asset"),
    path("cameras/", include("tracking.cameras.web_urls")),
    path("healthz", views.health, name="healthz"),
    path("api/status", views.status, name="status"),
    path("api/tracking", views.tracking_control, name="tracking-control"),
    path("api/positions", views.positions, name="positions"),
    path("api/positions/latest", views.latest_positions, name="positions-latest"),
    path("api/csi", views.csi, name="csi"),
]
