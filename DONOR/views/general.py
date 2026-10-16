# views/general.py
from django.shortcuts import render

from ..models import BloodRequest, Doner, Requester, RequesterNeed
from .helpers import get_registration_role


def index(request):
    """Blood Connect home page. The numbers shown are real, read from the database."""
    stats = {
        "donors": Doner.objects.count(),
        "requests": RequesterNeed.objects.count(),
        "donations": BloodRequest.objects.filter(status="Completed").count(),
        "verified": Requester.objects.filter(verification_status="Approved").count(),
    }
    return render(
        request,
        "index.html",
        {
            "stats": stats,
            "has_donor_session": bool(request.session.get("donor_id")),
            "requester_id": request.session.get("requester_id"),
            "registration_role": get_registration_role(request),
        },
    )
