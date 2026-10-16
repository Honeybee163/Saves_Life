from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone
from geopy.geocoders import Nominatim
from geopy.extra.rate_limiter import RateLimiter


from ..models import DONATION_COOLDOWN_MONTHS, add_months  # noqa: F401  (shared with models)


# ---------------------------------------------------------
# GEOCODING SETUP
# ---------------------------------------------------------
geolocator = Nominatim(user_agent="blood_connect_app", timeout=4)

geocode = RateLimiter(
    geolocator.geocode,
    min_delay_seconds=1,
    max_retries=1,
    error_wait_seconds=1,
    swallow_exceptions=True,
)














# Converts a location and city into latitude and longitude
# using the geocoding service.
def geocode_location(location, city=""):
    if not location:
        return None, None

    parts = [location, city, "Punjab", "Pakistan"]
    query = ", ".join(
        part.strip()
        for part in parts
        if part and part.strip()
    )

    result = geocode(
        query,
        country_codes="pk",
        exactly_one=True,
        addressdetails=True,
    )

    if result:
        return result.latitude, result.longitude

    return None, None

















# Gets the requester's hospital coordinates.
# If coordinates are missing, it geocodes the hospital location
# and saves the latitude and longitude in the database.
def ensure_requester_coordinates(requester):
    """
    Return (lat, lon) for the requester's hospital, geocoding and saving it
    if needed. Registration no longer collects a street address, so we geocode
    "<hospital name>, <city>" and fall back to the city centre so the existing
    map still has a sensible centre point.
    """
    if requester.latitude is not None and requester.longitude is not None:
        return requester.latitude, requester.longitude

    lat, lon = geocode_location(
        requester.location_text,
        requester.city,
    )

    if lat is None or lon is None:
        lat, lon = geocode_location(
            requester.city,
            "",
        )

    if lat is not None and lon is not None:
        requester.latitude, requester.longitude = lat, lon
        requester.save(
            update_fields=["latitude", "longitude"]
        )

    return lat, lon











# Returns the current registration role stored in the user's session,
# such as donor or requester.
def get_registration_role(request):
    return request.session.get("registration_role")











# Checks whether the user currently has an active donor or
# requester session.
def is_logged_in(request):
    return bool(
        request.session.get("donor_id")
        or request.session.get("requester_id")
    )












# Checks whether registration should be blocked because
# the user is already logged in.
def registration_blocked(request):
    return is_logged_in(request)


















# Reactivates donors whose temporary donation cooldown has expired.
# It changes their availability back to "Available" and returns
# the donors that were reactivated.
def reactivate_expired_donors():
    """
    Housekeeping: flip donors whose 2-month cooldown has ended back to
    'Available' (and let the caller notify them). Eligibility itself never
    depends on this running - see models.eligible_donors().
    """
    from ..models import Doner

    today = timezone.localdate()

    expired_donors = list(
        Doner.objects.filter(
            donor_availability="Temporarily unavailable",
            unavailable_until__lte=today,
        )
    )

    if expired_donors:
        Doner.objects.filter(
            id__in=[
                donor.id
                for donor in expired_donors
            ]
        ).update(
            donor_availability="Available",
            unavailable_until=None,
        )

    return expired_donors





# Returns donors who are currently eligible to receive
# a new blood request for the given blood group.
def available_matching_donors(blood_group):
    """Donors who may receive a new request for this blood group."""
    from ..models import eligible_donors

    return eligible_donors(blood_group)










# Checks whether a requester is allowed to access requester-only
# features based on their login and verification status.
# If access is denied, it returns an appropriate response.
def requester_feature_redirect(
    request,
    expected_requester_id=None,
):
    """
    Gate requester-only views. Returns a response if access is denied,
    otherwise None. Caller should load the requester after this.

    A requester that is not Approved is blocked on the server for every
    requester feature: state-changing (POST) calls get HTTP 403 with the
    verification message, page views are redirected to the status page.
    """
    from ..models import (
        NOT_VERIFIED_MESSAGE,
        Requester,
    )

    session_id = request.session.get("requester_id")

    if not session_id:
        messages.info(
            request,
            "Please register as a requester first.",
        )
        return redirect("register_requester")

    if (
        expected_requester_id is not None
        and session_id != expected_requester_id
    ):
        messages.info(
            request,
            "Please register as a requester first.",
        )
        return redirect("register_requester")

    requester = Requester.objects.filter(
        id=session_id
    ).first()

    if requester is None:
        messages.info(
            request,
            "Please register as a requester first.",
        )
        return redirect("register_requester")

    if requester.verification_status != "Approved":
        if request.method not in (
            "GET",
            "HEAD",
            "OPTIONS",
        ):
            return render(
                request,
                "requester_verification_status.html",
                {
                    "requester": requester,
                    "blocked_message": NOT_VERIFIED_MESSAGE,
                },
                status=403,
            )

        messages.warning(
            request,
            NOT_VERIFIED_MESSAGE,
        )

        return redirect(
            "requester_verification_status"
        )

    return None

