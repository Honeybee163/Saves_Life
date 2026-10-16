from datetime import date

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.conf import settings
from ..models import ( BloodRequest,Requester)
from ..form import RequesterNeedForm
from ..ranking import rank_donors
from ..security import rate_limit
from .helpers import (add_months,ensure_requester_coordinates,geocode_location,requester_feature_redirect)
from .matching import (available_matching_donors,cancel_need as cancel_need_service,complete_donation,dispatch_message,dispatch_need_to_matching_donors,refresh_need_status,restore_expired_donors_and_notify,run_housekeeping
)











# Wording for each kind of requester dashboard.
ROLE_COPY = {
    "attendant": {
        "eyebrow": "Patient attendant",
        "title": "Blood for your patient",
        "lead": (
            "Create a request for your patient. Matching donors are notified "
            "automatically, and the request closes by itself if nobody "
            "accepts in time."
        ),
        "name_label": "Patient's hospital",
    },
    "hospital": {
        "eyebrow": "Blood bank / hospital",
        "title": "Our blood requests",
        "lead": (
            "Create and track multiple blood needs for your hospital or blood "
            "bank. Matching available donors are notified automatically."
        ),
        "name_label": "Hospital / blood bank",
    },
    "ngo": {
        "eyebrow": "NGO",
        "title": "Blood requests we manage",
        "lead": (
            "Raise and follow blood needs on behalf of the patients your "
            "organisation supports. Matching donors are notified automatically."
        ),
        "name_label": "Organisation",
    },
}


def role_copy(requester):
    return ROLE_COPY.get(requester.requester_type, ROLE_COPY["hospital"])


# Gets a specific blood need that belongs to the given requester.
# It also returns a 404 error if the request does not exist or belongs to another requester.
def _get_need_for_requester(requester_id, need_id):
    from ..models import RequesterNeed

    return get_object_or_404(
        RequesterNeed.objects.select_related("requester"),
        id=need_id,
        requester_id=requester_id,
    )











# Creates a new blood request for an approved requester and sends the
# request to matching donors based on the required blood group.
def new_request(request, requester_id):
    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    requester = get_object_or_404(
        Requester,
        id=requester_id,
    )

    run_housekeeping()

    if request.method == "POST":
        form = RequesterNeedForm(request.POST)

        if requester.is_attendant:
            from django.conf import settings

            limit = getattr(settings, "ATTENDANT_MAX_ACTIVE_NEEDS", 3)
            active = requester.needs.filter(
                status__in=("Open", "Donor contacted", "Donor accepted")
            ).count()
            if active >= limit:
                messages.error(
                    request,
                    f"You already have {active} active blood requests. "
                    "Please wait for them to be fulfilled, expire or cancel "
                    "one before creating another.",
                )
                return redirect("requester_requests", requester_id=requester.id)

        if form.is_valid():

            need = form.save(commit=False)
            need.requester = requester
            need.status = "Open"
            need.save()

            created_count = dispatch_need_to_matching_donors(need)
            message = dispatch_message(need, created_count)
            if created_count:
                messages.success(request, message)
            else:
                messages.warning(request, message)

            return redirect(
                "get_donors_for_need",
                requester_id=requester.id,
                need_id=need.id,
            )

    else:
        form = RequesterNeedForm()

    return render(
        request,
        "new_request.html",
        {
            "form": form,
            "requester": requester,
        },
    )












# Finds the requester's latest active blood request and redirects to its
# donor list. If no active request exists, it asks the requester to create one.
def get_donors(request, requester_id):
    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    requester = get_object_or_404(Requester, id=requester_id)
    first_need = requester.needs.filter(status__in=('Open', 'Donor contacted', 'Donor accepted')).order_by('-created_at').first()
    if not first_need:
        messages.info(request, 'Create a blood request first to see available donors.')
        return redirect('new_request', requester_id=requester.id)
    return redirect('get_donors_for_need', requester_id=requester.id, need_id=first_need.id)















# Finds and displays donors who match the blood request, including their
# distance from the hospital and a match score used to rank the donors.
def get_donors_for_need(request, requester_id, need_id):
    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    requester = get_object_or_404(Requester, id=requester_id)
    need = _get_need_for_requester(requester_id, need_id)
    run_housekeeping()
    need.refresh_from_db()
    hospital_lat, hospital_lon = ensure_requester_coordinates(requester)
    if hospital_lat is None or hospital_lon is None:
        return render(request, 'donors.html', {'requester': requester, 'need': need, 'donors': [], 'map_donors': [], 'hospital_location': requester.location_text, 'error': 'Hospital location could not be found. Please check the hospital name and city.'})

    if not need.is_active:
        return render(request, 'donors.html', {'requester': requester, 'need': need, 'donors': [], 'map_donors': [], 'hospital_location': requester.location_text, 'hospital_lat': hospital_lat, 'hospital_lon': hospital_lon, 'error': f'This blood request is {need.status.lower()}, so no donors are shown.'})

    restore_expired_donors_and_notify()

    donors = list(available_matching_donors(need.required_blood_group))
    located = []
    lookups_left = 5  # each lookup is a slow external call
    for donor in donors:
        if not donor.approximate_location:
            continue
        if donor.latitude is None or donor.longitude is None:
            if lookups_left <= 0:
                continue
            lookups_left -= 1
            lat, lon = geocode_location(donor.approximate_location, donor.city)
            if lat is None or lon is None:
                continue
            donor.latitude, donor.longitude = lat, lon
            donor.save(update_fields=['latitude', 'longitude'])
        located.append(donor)

    # Smart ranking: distance (Haversine), time since the last donation and the
    # donor's track record on earlier requests. See DONOR/ranking.py.
    ranked = rank_donors(located, hospital_lat, hospital_lon)

    contacted = {}
    for donor_id, status in BloodRequest.objects.filter(need=need).values_list('donor_id', 'status'):
        if status == 'Accepted' or donor_id not in contacted:
            contacted[donor_id] = status

    donor_matches = []
    for item in ranked:
        donor = item['donor']
        donor.rank = item['rank']
        donor.distance = item['distance']
        donor.match_score = item['score']
        donor.score_breakdown = item['breakdown']
        donor.accepted_before = item['accepted']
        donor.donated_before = item['completed']
        donor.has_pending_request = contacted.get(donor.id) == 'Pending'
        donor.has_accepted_request = contacted.get(donor.id) == 'Accepted'
        donor_matches.append(donor)

    radius_options = list(getattr(settings, 'MAP_RADIUS_OPTIONS_KM', (5, 10, 20)))
    try:
        selected_radius = int(request.GET.get('radius', ''))
    except ValueError:
        selected_radius = None
    if selected_radius not in radius_options:
        selected_radius = None  # None = show every distance

    map_donors = [
        {
            'name': d.name, 'blood_group': d.blood_grp, 'lat': d.latitude, 'lon': d.longitude,
            'distance': d.distance, 'score': d.match_score, 'location': d.approximate_location,
            'rank': d.rank,
        }
        for d in donor_matches
    ]
    return render(request, 'donors.html', {
        'requester': requester, 'need': need, 'donors': donor_matches, 'map_donors': map_donors,
        'critical': need.urgency == 'Critical', 'hospital_location': requester.location_text,
        'hospital_lat': hospital_lat, 'hospital_lon': hospital_lon,
        'radius_options': radius_options, 'selected_radius': selected_radius,
    })











# Allows a requester to contact a selected donor for a specific blood need.
# It creates a BloodRequest, updates the need status, and notifies the donor.
@rate_limit("contact", limit=30, window=600)
def contact_donor(request, donor_id, requester_id, need_id=None):
    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    from ..models import Doner

    requester = get_object_or_404(Requester, id=requester_id)
    need = _get_need_for_requester(requester_id, need_id) if need_id else requester.needs.order_by('created_at').first()
    if need:
        run_housekeeping()
        need.refresh_from_db()
    if not need:
        messages.error(request, 'Please create a blood request first.')
        return redirect('new_request', requester_id=requester.id)
    if not need.is_active:
        messages.error(request, 'This blood request is no longer active.')
        return redirect('requester_requests', requester_id=requester.id)
    donor = get_object_or_404(Doner, id=donor_id)
    if not available_matching_donors(need.required_blood_group).filter(pk=donor.pk).exists():
        messages.error(request, 'This donor is currently unavailable.')
        return redirect('get_donors_for_need', requester_id=requester.id, need_id=need.id)
    existing = BloodRequest.objects.filter(need=need, donor=donor).first()
    if request.method == 'POST':
        if existing:
            messages.info(request, 'A request for this donor has already been created for this blood need.')
            return redirect('requester_requests', requester_id=requester.id)
        BloodRequest.objects.create(
            requester=requester, donor=donor, need=need,
            message=f'Blood group: {need.required_blood_group}. Units: {need.required_units}. Hospital: {requester.hospital_name}.',
        )
        refresh_need_status(need)

        from .notifications import notify_donor_new_request
        notify_donor_new_request(donor, requester, need)

        messages.success(request, f'Your {need.required_blood_group} request has been sent to {donor.name}.')
        return redirect('requester_requests', requester_id=requester.id)
    return render(request, 'contact_donor.html', {'donor': donor, 'requester': requester, 'need': need, 'existing_request': existing})









# Displays all blood needs and donor requests belonging to the requester.
def requester_requests(request, requester_id):
    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    requester = get_object_or_404(Requester, id=requester_id)
    run_housekeeping()  # close requests nobody answered in time before listing them
    needs = requester.needs.all().prefetch_related('donor_requests__donor')
    blood_requests = BloodRequest.objects.filter(requester=requester).select_related('donor', 'need')
    statuses = [need.status for need in needs]
    stats = {
        'active': sum(s in ('Open', 'Donor contacted', 'Donor accepted') for s in statuses),
        'fulfilled': statuses.count('Fulfilled'),
        'expired': statuses.count('Expired'),
    }
    return render(request, 'requester_requests.html', {
        'requester': requester, 'needs': needs, 'blood_requests': blood_requests,
        'role': role_copy(requester), 'stats': stats,
    })








# Allows a requester to cancel a complete blood request and all of its
# active donor requests.
def cancel_need(request, requester_id, need_id):
    """Requester withdraws a whole blood request (all its donor requests)."""
    if request.method != 'POST':
        return redirect('requester_requests', requester_id=requester_id)

    blocked = requester_feature_redirect(request, requester_id)
    if blocked:
        return blocked

    need = _get_need_for_requester(requester_id, need_id)
    if cancel_need_service(need, 'requester'):
        messages.info(request, 'Blood request cancelled. Any donors who had accepted are available again.')
    else:
        messages.info(request, 'This blood request can no longer be cancelled.')
    return redirect('requester_requests', requester_id=requester_id)


# Lets the requester confirm that an accepted donor really donated blood.
# Only the requester knows this for sure, so admins no longer do it. This
# starts the donor's 2-month cooldown and emails the donor.
def complete_donation_by_requester(request, request_id):
    if request.method != 'POST':
        return redirect('index')

    blocked = requester_feature_redirect(request)
    if blocked:
        return blocked

    requester_id = request.session.get('requester_id')
    blood_request = get_object_or_404(
        BloodRequest.objects.select_related('donor', 'need', 'requester'),
        id=request_id,
        requester_id=requester_id,
    )

    raw_date = (request.POST.get('donation_date') or '').strip()
    try:
        donation_date = date.fromisoformat(raw_date) if raw_date else None
        if (
            donation_date
            and blood_request.accepted_at
            and donation_date < timezone.localtime(blood_request.accepted_at).date()
        ):
            raise ValidationError('The donation date cannot be before the donor accepted the request.')
        done = complete_donation(blood_request, donation_date)
    except (ValueError, ValidationError) as exc:
        messages.error(
            request,
            exc.messages[0] if isinstance(exc, ValidationError) else 'Enter a valid donation date.',
        )
        return redirect('requester_requests', requester_id=requester_id)

    if not done:
        messages.error(request, 'Only an accepted request can be marked as a completed donation.')
        return redirect('requester_requests', requester_id=requester_id)

    blood_request.refresh_from_db()
    donor = blood_request.donor
    donor.refresh_from_db()

    from .notifications import notify_donor_donation_recorded
    notify_donor_donation_recorded(
        donor,
        blood_request.requester,
        blood_request.donation_date,
        add_months(blood_request.donation_date),
    )

    messages.success(
        request,
        f'Donation by {donor.name} recorded for {blood_request.donation_date:%d %b %Y}. '
        f'Thank you! The donor is unavailable until {donor.unavailable_until:%d %b %Y}.',
    )
    return redirect('requester_requests', requester_id=requester_id)
