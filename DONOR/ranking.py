"""
Smart donor ranking.

Every eligible donor gets a score from 0 to 100 built from three things:

    distance      40 pts   how far the donor is from the hospital (Haversine)
    rest          25 pts   how long since the donor last donated
    track record  35 pts   how often the donor said yes before

The three parts are returned separately so the requester can see *why* a donor
is ranked where they are.

The maths lives in plain functions that do not touch Django, so they are easy
to test. `rank_donors()` is the only place that reads the database.
"""
import math
from datetime import date

EARTH_RADIUS_KM = 6371.0088

# ---- weights (they add up to 100) ------------------------------------------
DISTANCE_MAX_POINTS = 40
REST_MAX_POINTS = 25
RESPONSE_MAX_POINTS = 20      # acceptance rate
EXPERIENCE_MAX_POINTS = 15    # number of donations already completed

# A donor this far away (or further) gets 0 distance points.
DISTANCE_FULL_PENALTY_KM = 25.0
# Resting longer than this adds nothing more (the 2-month cooldown is a floor).
REST_FULL_DAYS = 180
# A donor who never donated is scored as if they last gave blood this long ago.
REST_NEVER_DONATED_DAYS = 108
# Donations needed for full experience points.
EXPERIENCE_FULL_DONATIONS = 5


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km between two latitude/longitude points."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def distance_points(distance_km):
    """Closer is better. Unknown distance is scored 0 (ranked last)."""
    if distance_km is None:
        return 0.0
    share = max(0.0, 1 - distance_km / DISTANCE_FULL_PENALTY_KM)
    return DISTANCE_MAX_POINTS * share


def rest_points(last_donation_date, today):
    """A longer-rested donor is more ready to give blood again."""
    if last_donation_date is None:
        days = REST_NEVER_DONATED_DAYS
    else:
        days = max(0, (today - last_donation_date).days)
    return REST_MAX_POINTS * min(days, REST_FULL_DAYS) / REST_FULL_DAYS


def response_points(accepted, responded, completed):
    """
    Track record from earlier requests.

    accepted   requests the donor said yes to
    responded  requests the donor answered at all (yes, no, or backed out)
    completed  donations that were really made

    The acceptance rate is smoothed ((accepted + 1) / (responded + 2)) so a
    brand-new donor starts in the middle instead of at 0 or 100.
    """
    rate = (accepted + 1) / (responded + 2)
    experience = min(completed, EXPERIENCE_FULL_DONATIONS) / EXPERIENCE_FULL_DONATIONS
    return RESPONSE_MAX_POINTS * rate, EXPERIENCE_MAX_POINTS * experience


def score_donor(distance_km, last_donation_date, accepted, responded, completed, today=None):
    """Return (total, breakdown). `total` is 0-100, rounded to 1 decimal."""
    today = today or date.today()
    d = distance_points(distance_km)
    r = rest_points(last_donation_date, today)
    resp, exp = response_points(accepted, responded, completed)
    breakdown = {
        'distance': round(d, 1),
        'rest': round(r, 1),
        'response': round(resp, 1),
        'experience': round(exp, 1),
    }
    return round(d + r + resp + exp, 1), breakdown


def rank_key(item):
    """Sort best first: higher score, then nearer, then name (stable output)."""
    distance = item['distance'] if item['distance'] is not None else float('inf')
    return (-item['score'], distance, item['donor'].name)


def donor_history_counts(donor_ids):
    """
    {donor_id: (accepted, responded, completed)} from earlier blood requests.

    accepted   said yes at some point (accepted_at is set)
    responded  said yes, said no, or cancelled their own request
    completed  donation really happened
    Requests that were only withdrawn by the system / requester / admin before
    the donor answered do not count against the donor.
    """
    from django.db.models import Count, Q

    from .models import BloodRequest

    accepted_q = Q(accepted_at__isnull=False)
    responded_q = (
        Q(accepted_at__isnull=False)
        | Q(status='Rejected')
        | Q(status='Cancelled', cancelled_by='donor')
    )
    rows = (
        BloodRequest.objects.filter(donor_id__in=list(donor_ids))
        .order_by()  # the model's default ordering must not leak into GROUP BY
        .values('donor_id')
        .annotate(
            accepted=Count('id', filter=accepted_q),
            responded=Count('id', filter=responded_q),
            completed=Count('id', filter=Q(status='Completed')),
        )
    )
    return {
        row['donor_id']: (row['accepted'], row['responded'], row['completed'])
        for row in rows
    }


def rank_donors(donors, hospital_lat, hospital_lon, today=None, radius_km=None):
    """
    Score and sort donors (best first). Returns a list of dicts:

        {'donor', 'distance', 'score', 'breakdown', 'rank'}

    `distance` is None when the donor or the hospital has no coordinates; such
    donors are ranked last for distance but are not dropped (unless a radius is
    given, because an unknown distance cannot be shown to be inside it).
    """
    donors = list(donors)
    history = donor_history_counts([d.id for d in donors])
    ranked = []

    for donor in donors:
        distance = None
        if (
            hospital_lat is not None
            and hospital_lon is not None
            and donor.latitude is not None
            and donor.longitude is not None
        ):
            distance = round(
                haversine_km(hospital_lat, hospital_lon, donor.latitude, donor.longitude), 2
            )

        if radius_km is not None and (distance is None or distance > radius_km):
            continue

        accepted, responded, completed = history.get(donor.id, (0, 0, 0))
        score, breakdown = score_donor(
            distance, donor.last_donation_date, accepted, responded, completed, today
        )
        ranked.append({
            'donor': donor,
            'distance': distance,
            'score': score,
            'breakdown': breakdown,
            'accepted': accepted,
            'completed': completed,
        })

    ranked.sort(key=rank_key)
    for position, item in enumerate(ranked, start=1):
        item['rank'] = position
    return ranked
