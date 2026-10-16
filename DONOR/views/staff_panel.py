"""
Custom staff panel (/staff/) - ek simple UI jahan admin requesters ko
approve/reject kar sake, donor requests dekh/cancel kar sake (donation requester confirm karta hai), aur
blood needs dekh/cancel kar sake. Business logic wahi hai jo
`matching.py` mein pehle se hai; Django admin bhi pehle ki tarah chalta rahega.
"""
from functools import wraps
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from ..security import rate_limit
from ..models import BloodRequest, Doner, Requester, RequesterNeed, eligible_donors
from .matching import (
    approval_blocker,
    approve_requester,
    cancel_donor_request,
    cancel_need,
    reject_requester,
)

PAGE_SIZE = 15


# ---------------------------------------------------------------------
# Access control
# ---------------------------------------------------------------------
def staff_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        user = request.user
        if user.is_authenticated and user.is_staff and user.is_active:
            return view(request, *args, **kwargs)
        return redirect(
            f"{reverse('staff_login')}?next={quote(request.get_full_path())}"
        )

    return wrapper


def _safe_next(request, default):
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return default


def _paginate(request, queryset):
    page = Paginator(queryset, PAGE_SIZE).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)
    return page, params.urlencode()


@rate_limit("staff-login", limit=5, window=300)
def staff_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect("staff_dashboard")

    error = ""
    if request.method == "POST":
        user = authenticate(
            request,
            username=request.POST.get("username", "").strip(),
            password=request.POST.get("password", ""),
        )
        if user is not None and user.is_staff and user.is_active:
            login(request, user)
            return redirect(_safe_next(request, reverse("staff_dashboard")))
        error = "Invalid username or password, or this account is not staff."

    return render(
        request,
        "staff/login.html",
        {"error": error, "next": request.GET.get("next", "")},
    )


@require_POST
def staff_logout(request):
    logout(request)
    return redirect("staff_login")


# ---------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------
@staff_required
def staff_dashboard(request):
    pending_requesters = Requester.objects.filter(verification_status="Pending")
    awaiting_donation = BloodRequest.objects.filter(status="Accepted")

    context = {
        "active": "dashboard",
        "stats": {
            "pending_requesters": pending_requesters.count(),
            "awaiting_donation": awaiting_donation.count(),
            "pending_donor_requests": BloodRequest.objects.filter(status="Pending").count(),
            "active_needs": RequesterNeed.objects.filter(
                status__in=("Open", "Donor contacted", "Donor accepted")
            ).count(),
            "total_donors": Doner.objects.count(),
            "available_donors": eligible_donors().count(),
        },
        "recent_pending": pending_requesters.order_by("-created_at")[:5],
        "recent_accepted": awaiting_donation.select_related(
            "donor", "requester", "need"
        ).order_by("-accepted_at", "-created_at")[:5],
    }
    return render(request, "staff/dashboard.html", context)


# ---------------------------------------------------------------------
# Requesters (verification)
# ---------------------------------------------------------------------
@staff_required
def staff_requesters(request):
    status = request.GET.get("status", "Pending")
    query = request.GET.get("q", "").strip()

    queryset = Requester.objects.all().order_by("-created_at")
    if status in ("Pending", "Approved", "Rejected"):
        queryset = queryset.filter(verification_status=status)
    else:
        status = "All"
    if query:
        queryset = queryset.filter(
            Q(hospital_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
            | Q(city__icontains=query)
        )

    counts = {
        row["verification_status"]: row["n"]
        for row in Requester.objects.values("verification_status").annotate(n=Count("id"))
    }
    page, qs = _paginate(request, queryset)
    return render(
        request,
        "staff/requesters.html",
        {
            "active": "requesters",
            "page": page,
            "qs": qs,
            "status": status,
            "q": query,
            "tabs": [
                ("Pending", counts.get("Pending", 0)),
                ("Approved", counts.get("Approved", 0)),
                ("Rejected", counts.get("Rejected", 0)),
                ("All", sum(counts.values())),
            ],
        },
    )


@staff_required
def staff_requester_detail(request, requester_id):
    requester = get_object_or_404(Requester, id=requester_id)
    image_proof = bool(
        requester.proof_document
        and requester.proof_document.name.lower().endswith(
            (".jpg", ".jpeg", ".png", ".webp")
        )
    )
    return render(
        request,
        "staff/requester_detail.html",
        {
            "active": "requesters",
            "requester": requester,
            "image_proof": image_proof,
            "needs": requester.needs.all()[:10],
        },
    )


@staff_required
@require_POST
def staff_requester_approve(request, requester_id):
    requester = get_object_or_404(Requester, id=requester_id)
    blocker = None if requester.is_approved else approval_blocker(requester)
    if requester.is_approved:
        messages.info(request, f"{requester.hospital_name} is already approved.")
    elif blocker:
        messages.error(request, blocker)
    else:
        notified = approve_requester(requester, request.user)
        messages.success(
            request,
            f"{requester.hospital_name} approved. They can now create blood requests."
            + (f" {notified} donor(s) notified for an existing open request." if notified else ""),
        )
    return redirect(_safe_next(request, reverse("staff_requester_detail", args=[requester.id])))


@staff_required
@require_POST
def staff_requester_reject(request, requester_id):
    requester = get_object_or_404(Requester, id=requester_id)
    reason = (request.POST.get("rejection_reason") or "").strip()
    if not reason:
        messages.error(request, "A rejection reason is required.")
    else:
        reject_requester(requester, request.user, reason)
        messages.warning(request, f"{requester.hospital_name} was rejected.")
    return redirect(_safe_next(request, reverse("staff_requester_detail", args=[requester.id])))


# ---------------------------------------------------------------------
# Donor requests (read-only + cancel; donation is confirmed by the requester)
# ---------------------------------------------------------------------
@staff_required
def staff_donor_requests(request):
    status = request.GET.get("status", "Accepted")
    query = request.GET.get("q", "").strip()

    queryset = BloodRequest.objects.select_related("donor", "requester", "need").order_by(
        "-created_at"
    )
    if status in ("Pending", "Accepted", "Completed", "Rejected", "Cancelled"):
        queryset = queryset.filter(status=status)
    else:
        status = "All"
    if query:
        queryset = queryset.filter(
            Q(donor__name__icontains=query)
            | Q(donor__email__icontains=query)
            | Q(donor__phone__icontains=query)
            | Q(requester__hospital_name__icontains=query)
        )

    counts = {
        row["status"]: row["n"]
        for row in BloodRequest.objects.values("status").annotate(n=Count("id"))
    }
    page, qs = _paginate(request, queryset)
    return render(
        request,
        "staff/donor_requests.html",
        {
            "active": "donor_requests",
            "page": page,
            "qs": qs,
            "status": status,
            "q": query,
            "tabs": [
                (label, counts.get(label, 0))
                for label in ("Accepted", "Pending", "Completed", "Rejected", "Cancelled")
            ]
            + [("All", sum(counts.values()))],
        },
    )


@staff_required
@require_POST
def staff_donor_request_cancel(request, request_id):
    blood_request = get_object_or_404(BloodRequest, id=request_id)
    if cancel_donor_request(blood_request, "admin"):
        messages.success(request, "Request cancelled. No cooldown was applied to the donor.")
    else:
        messages.error(request, "Only a pending or accepted request can be cancelled.")
    return redirect(_safe_next(request, reverse("staff_donor_requests")))


# ---------------------------------------------------------------------
# Blood needs (requests created by hospitals)
# ---------------------------------------------------------------------
@staff_required
def staff_needs(request):
    status = request.GET.get("status", "Active")
    query = request.GET.get("q", "").strip()

    queryset = (
        RequesterNeed.objects.select_related("requester")
        .annotate(
            pending_n=Count("donor_requests", filter=Q(donor_requests__status="Pending")),
            accepted_n=Count("donor_requests", filter=Q(donor_requests__status="Accepted")),
        )
        .order_by("-created_at")
    )
    if status == "Active":
        queryset = queryset.filter(status__in=("Open", "Donor contacted", "Donor accepted"))
    elif status in ("Fulfilled", "Cancelled", "Expired"):
        queryset = queryset.filter(status=status)
    else:
        status = "All"
    if query:
        queryset = queryset.filter(
            Q(requester__hospital_name__icontains=query) | Q(patient_name__icontains=query)
        )

    page, qs = _paginate(request, queryset)
    return render(
        request,
        "staff/needs.html",
        {
            "active": "needs",
            "page": page,
            "qs": qs,
            "status": status,
            "q": query,
            "tabs": ["Active", "Fulfilled", "Cancelled", "Expired", "All"],
        },
    )


@staff_required
@require_POST
def staff_need_cancel(request, need_id):
    need = get_object_or_404(RequesterNeed, id=need_id)
    if cancel_need(need, "admin"):
        messages.success(request, "Blood request cancelled and accepted donors released.")
    else:
        messages.error(request, "This blood request can no longer be cancelled.")
    return redirect(_safe_next(request, reverse("staff_needs")))


# ---------------------------------------------------------------------
# Donors (read-only overview)
# ---------------------------------------------------------------------
@staff_required
def staff_donors(request):
    query = request.GET.get("q", "").strip()
    group = request.GET.get("group", "").strip()

    queryset = Doner.objects.all().order_by("name")
    if group:
        queryset = queryset.filter(blood_grp=group)
    if query:
        queryset = queryset.filter(
            Q(name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
            | Q(city__icontains=query)
        )

    page, qs = _paginate(request, queryset)
    for donor in page:
        donor.reason = donor.unavailability_reason()

    return render(
        request,
        "staff/donors.html",
        {
            "active": "donors",
            "page": page,
            "qs": qs,
            "q": query,
            "group": group,
            "groups": [g for g, _ in Doner._meta.get_field("blood_grp").choices],
        },
    )
