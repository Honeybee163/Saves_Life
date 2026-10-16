"""
URL configuration for BLOOD_DONOR project.

Uploaded proof documents (CNIC, hospital slips) are private: they are never
served from /media/. Staff download them through an authenticated view.
"""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path

handler404 = "DONOR.views.errors.page_not_found"
handler403 = "DONOR.views.errors.permission_denied"
handler400 = "DONOR.views.errors.bad_request"
handler500 = "DONOR.views.errors.server_error"

urlpatterns = [
    path(f"{settings.ADMIN_URL}/", admin.site.urls),
    path("", include("DONOR.urls")),
]
