from django.contrib import admin
from django.urls import include, path
from django.conf import settings

from tracker import views

urlpatterns = [
    path(f"{settings.ADMIN_URL}login/", views.admin_login),
    path(settings.ADMIN_URL, admin.site.urls),
    path("", include("tracker.urls")),
]
