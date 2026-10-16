
# views/donor.py
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from ..models import BloodRequest, Doner
from .matching import (accept_donor_request,cancel_donor_request,reject_donor_request,restore_expired_donors_and_notify,run_housekeeping)









# Shows the donor's dashboard with their assigned blood requests
# and current availability status.
def donor_dashboard(request):
    donor_id = request.session.get("donor_id")

    if not donor_id:
        messages.info(
            request,
            "Please register as a donor first "
            "to access your dashboard.",
        )
        return redirect("index")

    # Expires stale requests (so they vanish from this list), flips finished
    # cooldowns back to Available and sends any due "you can donate again" email.
    run_housekeeping()

    donor = get_object_or_404(
        Doner,
        id=donor_id,
    )

    blood_requests = (
        BloodRequest.objects
        .filter(donor=donor)
        .select_related("requester", "need")
    )

    return render(
        request,
        "donor_dashboard.html",
        {
            "donor": donor,
            "blood_requests": blood_requests,
            # Why the donor is not currently receiving new requests (or None).
            "unavailability_reason": donor.unavailability_reason(),
            "has_active_accepted": donor.has_active_accepted_request(),
            # Set while the 2-month post-donation rest period is running.
            "cooldown_until": (
                donor.unavailable_until
                if donor.unavailable_until and donor.unavailable_until > timezone.localdate()
                else None
            ),
        },
    )







# Handles donor actions on a blood request, such as accepting,
# rejecting, or cancelling the request.
def donor_request_action(request, request_id, action):
    if request.method != "POST":
        return redirect("donor_dashboard")

    donor_id = request.session.get("donor_id")

    if not donor_id:
        messages.info(
            request,
            "Please register as a donor first.",
        )
        return redirect("index")

    if action not in ("accept", "reject", "cancel"):
        messages.error(request, "Unknown action.")
        return redirect("donor_dashboard")

    blood_request = get_object_or_404(
        BloodRequest.objects.select_related(
            "donor",
            "requester",
            "need",
        ),
        id=request_id,
        donor_id=donor_id,
    )

    if action == "accept":
        ok, message = accept_donor_request(blood_request)
        (messages.success if ok else messages.error)(request, message)

    elif action == "reject":
        if reject_donor_request(blood_request):
            messages.info(request, "Request rejected.")
        else:
            messages.info(request, "This request has already been processed.")

    elif action == "cancel":
        # Donor withdraws from a request they accepted (or one still pending).
        if cancel_donor_request(blood_request, "donor"):
            messages.info(
                request,
                "Request cancelled. No donation was recorded, so you are "
                "available for new requests again.",
            )
        else:
            messages.info(request, "This request can no longer be cancelled.")

    return redirect("donor_dashboard")






# Allows a requester to cancel their own pending or accepted
# blood request before the donation is confirmed.
def cancel_blood_request(request, request_id):
    if request.method != "POST":
        return redirect("index")

    from .helpers import requester_feature_redirect

    blocked = requester_feature_redirect(request)
    if blocked:
        return blocked

    requester_id = request.session.get("requester_id")

    blood_request = get_object_or_404(
        BloodRequest,
        id=request_id,
        requester_id=requester_id,
        status__in=["Pending", "Accepted"],
    )

    was_accepted = blood_request.status == "Accepted"
    cancel_donor_request(blood_request, "requester")

    if was_accepted:
        messages.info(
            request,
            "Accepted request cancelled. No donation was confirmed, so the "
            "donor is available for new requests again.",
        )
    else:
        messages.info(
            request,
            "Blood request cancelled.",
        )

    return redirect(
        "requester_requests",
        requester_id=requester_id,
    )
