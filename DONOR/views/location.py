"""
POST /location/refresh/ - looks up the map position of the logged-in donor or
requester in the background, right after registration, so the registration
request itself stays fast. A separate request is used (instead of a thread)
because serverless hosts such as Vercel freeze a function once it has replied.
"""
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from ..models import Doner, Requester
from ..security import rate_limit
from .helpers import ensure_requester_coordinates, geocode_location


@require_POST
@rate_limit("geo", limit=10, window=60, json=True)
def refresh_location(request):
    updated = False
    donor_id = request.session.get("donor_id")
    requester_id = request.session.get("requester_id")

    if donor_id:
        donor = Doner.objects.filter(pk=donor_id).first()
        if donor and donor.latitude is None and donor.approximate_location:
            lat, lon = geocode_location(donor.approximate_location, donor.city)
            if lat is not None and lon is not None:
                donor.latitude, donor.longitude = lat, lon
                donor.save(update_fields=["latitude", "longitude"])
                updated = True
    elif requester_id:
        requester = Requester.objects.filter(pk=requester_id).first()
        if requester and requester.latitude is None:
            lat, lon = ensure_requester_coordinates(requester)
            updated = lat is not None

    request.session.pop("needs_geocode", None)
    return JsonResponse({"ok": True, "updated": updated})
