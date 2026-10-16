"""
Staff analytics (/staff/analytics/): Chart.js charts for
  1. requests by blood group (and how each ended),
  2. how many requests were fulfilled,
  3. average donor response time.
All numbers are computed here; the template only draws them.
"""
from collections import defaultdict
from datetime import timedelta

from django.shortcuts import render
from django.utils import timezone

from ..models import BLOOD_GROUPS, BloodRequest, RequesterNeed
from .staff_panel import staff_required

BLOOD_GROUP_KEYS = [key for key, _ in BLOOD_GROUPS]

RANGES = (
    ("7", "Last 7 days", 7),
    ("30", "Last 30 days", 30),
    ("90", "Last 90 days", 90),
    ("all", "All time", None),
)

ACTIVE_STATUSES = ("Open", "Donor contacted", "Donor accepted")


def format_minutes(minutes):
    """12.4 -> '12 min', 185 -> '3h 05m', None -> '—'."""
    if minutes is None:
        return "—"
    minutes = float(minutes)
    if minutes < 1:
        return "< 1 min"
    if minutes < 60:
        return f"{minutes:.0f} min"
    hours, rest = divmod(int(round(minutes)), 60)
    if hours < 24:
        return f"{hours}h {rest:02d}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def _average(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def build_analytics(since=None):
    """Return every figure the analytics page needs (pure data, easy to test)."""
    needs = RequesterNeed.objects.all()
    donor_requests = BloodRequest.objects.all()
    if since is not None:
        needs = needs.filter(created_at__gte=since)
        donor_requests = donor_requests.filter(created_at__gte=since)

    # ---- requests by blood group, split by how they ended ---------------
    per_group = {
        key: {"Fulfilled": 0, "Active": 0, "Expired": 0, "Cancelled": 0}
        for key in BLOOD_GROUP_KEYS
    }
    status_totals = {"Fulfilled": 0, "Active": 0, "Expired": 0, "Cancelled": 0}

    for group, status in needs.values_list("required_blood_group", "status"):
        if status == "Fulfilled":
            bucket = "Fulfilled"
        elif status in ACTIVE_STATUSES:
            bucket = "Active"
        elif status == "Expired":
            bucket = "Expired"
        else:
            bucket = "Cancelled"
        per_group.setdefault(
            group, {"Fulfilled": 0, "Active": 0, "Expired": 0, "Cancelled": 0}
        )[bucket] += 1
        status_totals[bucket] += 1

    total_needs = sum(status_totals.values())
    # Rate over requests that have an outcome (still-active ones are undecided).
    decided = total_needs - status_totals["Active"]
    fulfillment_rate = (
        round(100 * status_totals["Fulfilled"] / decided) if decided else None
    )

    # ---- response times ---------------------------------------------------
    # A donor "responded" when they accepted or rejected (or later completed).
    response_minutes = defaultdict(list)
    all_response_minutes = []
    for group, created, responded in donor_requests.filter(
        status__in=("Accepted", "Rejected", "Completed"),
        responded_at__isnull=False,
    ).values_list("donor__blood_grp", "created_at", "responded_at"):
        minutes = max((responded - created).total_seconds() / 60, 0)
        response_minutes[group].append(minutes)
        all_response_minutes.append(minutes)

    # Time until the FIRST donor said yes, per blood request.
    first_accept = {}
    for need_id, need_created, accepted in donor_requests.filter(
        accepted_at__isnull=False, need__isnull=False
    ).values_list("need_id", "need__created_at", "accepted_at"):
        minutes = max((accepted - need_created).total_seconds() / 60, 0)
        if need_id not in first_accept or minutes < first_accept[need_id]:
            first_accept[need_id] = minutes

    groups = [key for key in BLOOD_GROUP_KEYS]
    response_by_group = [
        (
            round(_average(response_minutes[g]), 1)
            if response_minutes.get(g)
            else None
        )
        for g in groups
    ]

    # ---- daily trend --------------------------------------------------------
    per_day = defaultdict(int)
    for created in needs.values_list("created_at", flat=True):
        per_day[timezone.localtime(created).date()] += 1
    trend_labels, trend_values = [], []
    if per_day:
        day = min(per_day)
        last = timezone.localdate()
        # Keep the line chart readable on "all time".
        day = max(day, last - timedelta(days=120))
        while day <= last:
            trend_labels.append(f"{day:%d %b}")
            trend_values.append(per_day.get(day, 0))
            day += timedelta(days=1)

    avg_response = _average(all_response_minutes)
    avg_first_accept = _average(first_accept.values())

    return {
        "labels": groups,
        "by_group": {
            status: [per_group[g][status] for g in groups]
            for status in ("Fulfilled", "Active", "Expired", "Cancelled")
        },
        "status_totals": status_totals,
        "response_by_group": response_by_group,
        "trend": {"labels": trend_labels, "values": trend_values},
        "cards": {
            "total_needs": total_needs,
            "fulfilled": status_totals["Fulfilled"],
            "expired": status_totals["Expired"],
            "fulfillment_rate": fulfillment_rate,
            "avg_response": format_minutes(avg_response),
            "avg_first_accept": format_minutes(avg_first_accept),
            "responses": len(all_response_minutes),
        },
    }


@staff_required
def staff_analytics(request):
    selected = request.GET.get("range", "30")
    days = {key: d for key, _, d in RANGES}.get(selected, 30)
    if selected not in {key for key, _, _ in RANGES}:
        selected = "30"

    since = timezone.now() - timedelta(days=days) if days else None
    data = build_analytics(since)

    return render(
        request,
        "staff/analytics.html",
        {
            "active": "analytics",
            "ranges": [(key, label) for key, label, _ in RANGES],
            "selected": selected,
            "data": data,
            "cards": data["cards"],
        },
    )
