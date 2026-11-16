from django.urls import path
from . import views
from django.templatetags.static import static as static_url

from .views.staff import download_requester_proof
from .views.location import refresh_location
from .views.tiles import map_tile
from .views.push import push_public_key, push_subscribe, push_unsubscribe, service_worker

from django.shortcuts import redirect
from django.templatetags.static import static as static_url

def favicon(request):
    return redirect(static_url('DONOR/favicon.ico'), permanent=True)



urlpatterns = [
    path('favicon.ico', favicon, name='favicon'),
    path('sw.js', service_worker, name='service_worker'),
    path('push/public-key/', push_public_key, name='push_public_key'),
    path('push/subscribe/', push_subscribe, name='push_subscribe'),
    path('push/unsubscribe/', push_unsubscribe, name='push_unsubscribe'),
    path('location/refresh/', refresh_location, name='refresh_location'),
    path('map-tiles/<int:z>/<int:x>/<int:y>.png', map_tile, name='map_tile'),
    path('', views.index, name='index'),
    path('register/', views.register_donor, name='register_donor'),
    path('register-requester/', views.register_requester, name='register_requester'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('staff/', views.staff_dashboard, name='staff_dashboard'),
    path('staff/login/', views.staff_login, name='staff_login'),
    path('staff/logout/', views.staff_logout, name='staff_logout'),
    path('staff/requesters/', views.staff_requesters, name='staff_requesters'),
    path('staff/requesters/<int:requester_id>/', views.staff_requester_detail, name='staff_requester_detail'),
    path('staff/requesters/<int:requester_id>/approve/', views.staff_requester_approve, name='staff_requester_approve'),
    path('staff/requesters/<int:requester_id>/reject/', views.staff_requester_reject, name='staff_requester_reject'),
    path('staff/donor-requests/', views.staff_donor_requests, name='staff_donor_requests'),
    path('staff/donor-requests/<int:request_id>/cancel/', views.staff_donor_request_cancel, name='staff_donor_request_cancel'),
    path('staff/needs/', views.staff_needs, name='staff_needs'),
    path('staff/needs/<int:need_id>/cancel/', views.staff_need_cancel, name='staff_need_cancel'),
    path('staff/donors/', views.staff_donors, name='staff_donors'),
    path('verify-email/', views.verify_email, name='verify_email'),
    path('forgot-password/', views.forgot_password, name='forgot_password'),
    path('reset-password/<str:token>/', views.reset_password, name='reset_password'),
    path(
        'requester-verification/',
        views.requester_verification_status,
        name='requester_verification_status',
    ),
    path(
        'staff/requester-proof/<int:requester_id>/',
        download_requester_proof,
        name='admin_requester_proof',
    ),
    path('requester/<int:requester_id>/new-request/', views.new_request, name='new_request'),
    path('get-donors/<int:requester_id>/', views.get_donors, name='get_donors'),
    path('get-donors/<int:requester_id>/<int:need_id>/', views.get_donors_for_need, name='get_donors_for_need'),
    path('contact-donor/<int:donor_id>/<int:requester_id>/', views.contact_donor, name='contact_donor'),
    path('contact-donor/<int:donor_id>/<int:requester_id>/<int:need_id>/', views.contact_donor, name='contact_donor_for_need'),
    path('my-requests/<int:requester_id>/', views.requester_requests, name='requester_requests'),
    path('donor-dashboard/', views.donor_dashboard, name='donor_dashboard'),
    path('donor-history/', views.donor_history, name='donor_history'),
    path('donor-certificate/<int:request_id>/', views.donor_certificate, name='donor_certificate'),
    path('staff/analytics/', views.staff_analytics, name='staff_analytics'),
    path('cron/maintenance/', views.cron_maintenance, name='cron_maintenance'),
    path('donor-request/<int:request_id>/<str:action>/', views.donor_request_action, name='donor_request_action'),
    path('complete-donation/<int:request_id>/', views.complete_donation_by_requester, name='complete_donation_by_requester'),
    path('cancel-request/<int:request_id>/', views.cancel_blood_request, name='cancel_blood_request'),
    path('requester/<int:requester_id>/cancel-need/<int:need_id>/', views.cancel_need, name='cancel_need'),
    path('chatbot/ask/', views.chatbot_ask, name='chatbot_ask'),
    path('chatbot/ask-stream/', views.chatbot_ask_stream, name='chatbot_ask_stream'),
]
