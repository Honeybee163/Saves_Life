from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from ..models import BloodRequest, Doner, RequesterNeed
from ..ranking import rank_donors
from .helpers import (add_months,available_matching_donors,reactivate_expired_donors,ensure_requester_coordinates)
from .notifications import (notify_donor_availability_restored,notify_donor_new_request,notify_donor_request_cancelled_by_requester,notify_requester_need_expired,send_cooldown_reminder)


ACTIVE_DONOR_REQUEST_STATUSES = ("Pending", "Accepted")





# Reactivates donors whose temporary unavailability period has ended
# and sends them a notification that they are available again.
def restore_expired_donors_and_notify():
    restored = reactivate_expired_donors()

    for donor in restored:
        # Same email as the scheduled reminder, so mark it as sent too -
        # otherwise send_due_cooldown_reminders() would mail the donor twice.
        if notify_donor_availability_restored(donor):
            Doner.objects.filter(pk=donor.pk).update(
                cooldown_reminder_due_on=None
            )

    return restored


# ---------------------------------------------------------
# Cooldown-over reminder emails
# ---------------------------------------------------------
def send_due_cooldown_reminders(today=None):
    """
    Email every donor whose post-donation rest period is over ("Ab aap dobara
    donate kar sakte hain"). `cooldown_reminder_due_on` is set when a donation
    is recorded and cleared only after the email was really sent, so a failed
    SMTP call is retried on the next run. Returns the number of emails sent.
    """
    today = today or timezone.localdate()
    sent = 0

    due = Doner.objects.filter(
        cooldown_reminder_due_on__isnull=False,
        cooldown_reminder_due_on__lte=today,
    )

    for donor in due:
        # A newer donation may have pushed the cooldown further out.
        if donor.unavailable_until and donor.unavailable_until > today:
            continue

        if send_cooldown_reminder(donor):
            Doner.objects.filter(pk=donor.pk).update(
                cooldown_reminder_due_on=None
            )
            sent += 1

    return sent


# ---------------------------------------------------------
# Request expiry
# ---------------------------------------------------------
def expire_need(need):
    """
    Close a blood request nobody accepted in time. Donors who were asked but
    never answered are released (their pending request is cancelled by the
    system) and no new donor is ever contacted for it again.
    Returns True if the request was expired by this call.
    """
    with transaction.atomic():
        need = (
            RequesterNeed.objects.select_for_update(of=("self",))
            .select_related("requester")
            .get(pk=need.pk)
        )

        if not need.is_past_expiry:
            return False

        now = timezone.now()

        need.donor_requests.filter(status="Pending").update(
            status="Cancelled",
            responded_at=now,
            cancelled_at=now,
            cancelled_by="system",
        )

        need.status = "Expired"
        need.expired_at = now
        need.save(update_fields=["status", "expired_at"])

    notify_requester_need_expired(need)
    return True


def expire_stale_needs(now=None):
    """Expire every open request whose answer window has closed."""
    now = now or timezone.now()
    expired = 0

    stale = RequesterNeed.objects.filter(
        status__in=("Open", "Donor contacted"),
        expires_at__isnull=False,
        expires_at__lte=now,
    )

    for need in stale:
        if expire_need(need):
            expired += 1

    return expired


def run_housekeeping():
    """
    Everything time-based. It is derived from the data, so it is safe to call
    from anywhere (page views, the cron endpoint, `manage.py run_maintenance`)
    and safe to call twice. Returns a small summary dict.
    """
    expired = expire_stale_needs()
    escalated = escalate_waiting_needs()
    restored = len(restore_expired_donors_and_notify())
    reminders = send_due_cooldown_reminders()

    return {
        "needs_expired": expired,
        "donors_alerted_in_new_waves": escalated,
        "donors_restored": restored,
        "cooldown_reminders_sent": reminders,
    }










# ---------------------------------------------------------
# Blood request (RequesterNeed) status
# ---------------------------------------------------------

# Updates a blood request's status based on the current statuses
# of all donor requests associated with it.
def refresh_need_status(need):
    """
    Recompute a blood request's status from its donor requests.
    Cancelled / Expired requests are terminal and never reopened here.
    """
    if need.status in ("Cancelled", "Expired"):
        return need.status

    statuses = list(
        need.donor_requests.values_list(
            "status",
            flat=True,
        )
    )

    completed = statuses.count("Completed")

    if completed >= need.required_units:
        new_status = "Fulfilled"
    elif "Accepted" in statuses:
        new_status = "Donor accepted"
    elif "Pending" in statuses:
        new_status = "Donor contacted"
    else:
        new_status = "Open"

    fields = []

    if need.status != new_status:
        need.status = new_status
        fields.append("status")

    if (
        new_status == "Fulfilled"
        and need.completed_at is None
    ):
        need.completed_at = timezone.now()
        fields.append("completed_at")

    if fields:
        need.save(update_fields=fields)

    if new_status == "Fulfilled":
        # Nobody else needs to be asked for a fulfilled request.
        now = timezone.now()

        need.donor_requests.filter(
            status="Pending"
        ).update(
            status="Cancelled",
            responded_at=now,
            cancelled_at=now,
            cancelled_by="system",
        )

    return new_status















# ---------------------------------------------------------
# Automatic matching (smart, in waves)
# ---------------------------------------------------------
def wave_settings(urgency):
    """{'first_wave', 'next_wave', 'interval_minutes'} for an urgency level."""
    waves = getattr(settings, "DISPATCH_WAVES", {})
    return waves.get(urgency) or waves.get("Normal") or {
        "first_wave": 5,
        "next_wave": 5,
        "interval_minutes": 120,
    }


# Finds eligible donors for a blood request, ranks them (distance, rest since
# the last donation, track record) and creates a BloodRequest for the best
# `limit` donors who have not already been contacted.
def _send_wave(need, limit):
    """
    Contact the next `limit` best-ranked donors who were not contacted yet.
    Returns how many were contacted.

    Eligibility is decided in the database (models.eligible_donors), so
    donors with an accepted request, inside the 2-month cooldown, or who
    switched themselves off never receive the request.
    """
    restore_expired_donors_and_notify()

    already_notified = set(
        BloodRequest.objects.filter(need=need).values_list("donor_id", flat=True)
    )

    candidates = [
        donor
        for donor in available_matching_donors(need.required_blood_group)
        if donor.id not in already_notified
    ]

    if not candidates:
        return 0

    hospital_lat, hospital_lon = ensure_requester_coordinates(need.requester)
    ranked = rank_donors(candidates, hospital_lat, hospital_lon)

    created_count = 0
    created_pairs = []

    message = (
        f"Blood group: {need.required_blood_group}. "
        f"Units: {need.required_units}. "
        f"Hospital: {need.requester.hospital_name}."
    )

    with transaction.atomic():
        for item in ranked:
            if created_count >= limit:
                break

            donor = item["donor"]

            try:
                with transaction.atomic():
                    BloodRequest.objects.create(
                        requester=need.requester,
                        donor=donor,
                        need=need,
                        message=message,
                    )
            except IntegrityError:
                continue

            created_count += 1
            created_pairs.append(donor)

        if created_count:
            refresh_need_status(need)

            requester = need.requester

            if requester.request_status == "Open":
                requester.request_status = "Donor contacted"
                requester.save(
                    update_fields=["request_status"]
                )

    for donor in created_pairs:
        notify_donor_new_request(
            donor,
            need.requester,
            need,
        )

    return created_count


def dispatch_need_to_matching_donors(need):
    """
    First alert for a new blood request: the best-ranked donors for its
    urgency (Critical alerts the most). Returns the number of donors alerted.
    More donors are added later by escalate_need() if nobody accepts.
    """
    if not need.is_active or not need.requester.is_approved:
        return 0

    if need.is_past_expiry:
        expire_need(need)
        return 0

    return _send_wave(need, wave_settings(need.urgency)["first_wave"])


def escalate_need(need, now=None):
    """
    Widen the circle: if nobody has accepted and the last wave went out more
    than `interval_minutes` ago, alert the next best donors.
    Returns the number of donors alerted (0 = nothing to do).
    """
    now = now or timezone.now()

    if need.status not in ("Open", "Donor contacted"):
        return 0

    if need.is_past_expiry or not need.requester.is_approved:
        return 0

    requests = BloodRequest.objects.filter(need=need)

    if requests.filter(status="Accepted").exists():
        return 0

    # Time of the last alert. If nobody was alerted yet (no donor was available
    # when the request was made) the request's own creation time counts, so
    # we look for newly registered donors once per interval, not on every page view.
    last_wave = (
        requests.order_by("-created_at").values_list("created_at", flat=True).first()
        or need.created_at
    )

    interval = timedelta(minutes=wave_settings(need.urgency)["interval_minutes"])
    if now - last_wave < interval:
        return 0

    return _send_wave(need, wave_settings(need.urgency)["next_wave"])


def escalate_waiting_needs(now=None):
    """Run escalate_need() for every open request. Returns donors alerted."""
    alerted = 0

    for need in RequesterNeed.objects.filter(
        status__in=("Open", "Donor contacted")
    ).select_related("requester"):
        alerted += escalate_need(need, now)

    return alerted


# Creates a user-friendly message based on how many donors
# were successfully contacted for a blood request.
def dispatch_message(need, created_count):
    if created_count:
        extra = (
            " More donors are alerted automatically if nobody accepts soon."
            if need.urgency != "Critical"
            else " This is a Critical request, so the widest alert went out. "
            "More donors are added every few minutes until someone accepts."
        )
        return (
            f"Blood request sent to the top-ranked "
            f"{created_count} available "
            f"{need.required_blood_group} donor"
            f"{'s' if created_count != 1 else ''}.{extra}"
        )

    return "No available donors found for this blood group."








# ---------------------------------------------------------
# Donor responses
# ---------------------------------------------------------

# Allows a donor to accept a pending blood request while checking
# that the donor and request are still eligible.
def accept_donor_request(blood_request):
    """
    Donor accepts a request. Returns (ok, message).

    Accepting makes the donor unavailable for new requests (until the
    donation is completed or the request is cancelled). It does NOT mean blood
    was donated - that is confirmed separately by an admin.
    """
    with transaction.atomic():
        # Lock the donor row so two simultaneous accepts cannot both succeed
        # (effective on PostgreSQL; SQLite serialises writes anyway).
        donor = Doner.objects.select_for_update().get(
            pk=blood_request.donor_id
        )

        blood_request = (
            BloodRequest.objects.select_for_update(
                of=("self",)
            )
            .select_related("requester", "need")
            .get(pk=blood_request.pk)
        )

        if blood_request.status != "Pending":
            return (
                False,
                "This request has already been processed.",
            )

        requester = blood_request.requester
        need = blood_request.need
        now = timezone.now()

        if need and need.is_past_expiry:
            expire_need(need)
            return (
                False,
                "This blood request has expired, so it can no longer "
                "be accepted.",
            )

        if not requester.is_approved or (
            need and not need.is_active
        ):
            blood_request.status = "Cancelled"
            blood_request.responded_at = now
            blood_request.cancelled_at = now
            blood_request.cancelled_by = "system"

            blood_request.save(
                update_fields=[
                    "status",
                    "responded_at",
                    "cancelled_at",
                    "cancelled_by",
                ]
            )

            return (
                False,
                "This blood request is no longer active.",
            )

        if donor.has_active_accepted_request():
            return (
                False,
                "You have already accepted another request. "
                "Please finish or cancel it before accepting a new one.",
            )

        today = timezone.localdate()

        if (
            donor.unavailable_until
            and donor.unavailable_until > today
        ):
            return (
                False,
                "You are in your post-donation rest period until "
                f"{donor.unavailable_until:%d %b %Y} "
                "and cannot accept requests.",
            )

        blood_request.status = "Accepted"
        blood_request.responded_at = now
        blood_request.accepted_at = now

        blood_request.save(
            update_fields=[
                "status",
                "responded_at",
                "accepted_at",
            ]
        )

        if need:
            refresh_need_status(need)

        requester.request_status = "Donor accepted"
        requester.save(
            update_fields=["request_status"]
        )

    return (
        True,
        "Request accepted. The requester can now see your contact "
        "information. You will not receive new requests until this one "
        "is completed or cancelled.",
    )













# Rejects a pending blood request when the donor does not
# want to accept it.
def reject_donor_request(blood_request):
    """Donor declines a pending request."""
    if blood_request.status != "Pending":
        return False

    now = timezone.now()

    blood_request.status = "Rejected"
    blood_request.responded_at = now

    blood_request.save(
        update_fields=[
            "status",
            "responded_at",
        ]
    )

    if blood_request.need:
        refresh_need_status(
            blood_request.need
        )

    return True














# Cancels a pending or accepted donor request and immediately
# makes the donor eligible for new requests again.
def cancel_donor_request(blood_request, by):
    """
    Cancel a pending/accepted donor request. `by` is 'donor', 'requester',
    'admin' or 'system'. No donation happened, so no cooldown is applied and
    the donor becomes eligible again straight away (unless another rule applies).
    """
    if (
        blood_request.status
        not in ACTIVE_DONOR_REQUEST_STATUSES
    ):
        return False

    was_accepted = blood_request.status == "Accepted"

    now = timezone.now()

    blood_request.status = "Cancelled"
    blood_request.responded_at = now
    blood_request.cancelled_at = now
    blood_request.cancelled_by = by

    blood_request.save(
        update_fields=[
            "status",
            "responded_at",
            "cancelled_at",
            "cancelled_by",
        ]
    )

    if blood_request.need:
        refresh_need_status(
            blood_request.need
        )

    # The requester called off a request the donor had accepted: tell the
    # donor that blood is already arranged and that they are available again.
    if by == "requester" and was_accepted:
        notify_donor_request_cancelled_by_requester(
            blood_request.donor,
            blood_request.requester,
            blood_request.need,
        )

    return True
















# Cancels an entire blood request created by a requester
# and releases all donors connected to that request.
@transaction.atomic
def cancel_need(need, by="requester"):
    """Requester withdraws a whole blood request: every open donor request is
    cancelled, so accepted donors are released immediately."""
    if need.status in (
        "Fulfilled",
        "Cancelled",
        "Expired",
    ):
        return False

    for blood_request in need.donor_requests.filter(
        status__in=ACTIVE_DONOR_REQUEST_STATUSES
    ):
        cancel_donor_request(
            blood_request,
            by,
        )

    need.status = "Cancelled"
    need.cancelled_at = timezone.now()

    need.save(
        update_fields=[
            "status",
            "cancelled_at",
        ]
    )

    return True









# ---------------------------------------------------------
# Donation completion (admin)
# ---------------------------------------------------------

# Records a confirmed blood donation, updates the donor's
# cooldown period, and completes the related blood request.
@transaction.atomic
def complete_donation(
    blood_request,
    donation_date=None,
):
    """
    Record an actual donation and start the 2-month cooldown.

    Only an Accepted request can be completed. `donation_date` is the real
    donation date (defaults to today, cannot be in the future); the donor's
    next available date is exactly two calendar months later.
    Returns True on success, False if the request is not in Accepted state.
    """
    blood_request = (
        BloodRequest.objects.select_for_update(
            of=("self",)
        )
        .select_related(
            "donor",
            "need",
            "requester",
        )
        .get(pk=blood_request.pk)
    )

    if blood_request.status != "Accepted":
        return False

    today = timezone.localdate()
    donation_date = donation_date or today

    if donation_date > today:
        raise ValidationError(
            "The donation date cannot be in the future."
        )

    now = timezone.now()
    donor = blood_request.donor
    next_available = add_months(donation_date)

    blood_request.status = "Completed"
    blood_request.responded_at = (
        blood_request.responded_at or now
    )
    blood_request.completed_at = now
    blood_request.donation_date = donation_date

    blood_request.save(
        update_fields=[
            "status",
            "responded_at",
            "completed_at",
            "donation_date",
        ]
    )

    donor.last_donation_date = donation_date
    donor.unavailable_until = next_available
    # "Ab aap dobara donate kar sakte hain" email goes out on this date.
    donor.cooldown_reminder_due_on = next_available
    donor.donor_availability = (
        "Temporarily unavailable"
        if next_available > today
        else "Available"
    )

    donor.save(
        update_fields=[
            "donor_availability",
            "last_donation_date",
            "unavailable_until",
            "cooldown_reminder_due_on",
        ]
    )

    # The donor is resting now: withdraw anything else still waiting on them.
    for other in (
        BloodRequest.objects.filter(
            donor=donor,
            status="Pending",
        )
        .exclude(id=blood_request.id)
        .select_related("need")
    ):
        cancel_donor_request(
            other,
            "system",
        )

    need = blood_request.need

    if need:
        refresh_need_status(need)

    requester = blood_request.requester

    if need is None or need.status == "Fulfilled":
        requester.request_status = "Fulfilled"
        requester.save(
            update_fields=["request_status"]
        )

    return True










# ---------------------------------------------------------
# Requester verification (admin)
# ---------------------------------------------------------

# Why an admin cannot approve this requester yet (or None if approval is fine).
def approval_blocker(requester):
    """
    A Patient Attendant is approved on the strength of the hospital document
    they uploaded - an email code alone is not enough - and the email must be
    confirmed too, so a reply from the hospital/admin actually reaches them.
    """
    if requester.is_attendant:
        if not requester.proof_document:
            return "This attendant has not uploaded a hospital document yet."
        if not requester.email_verified:
            return "This attendant has not confirmed their email yet (code not entered)."
    return None


# Approves a requester account and, if it has an older open
# blood request, sends that request to matching donors.
def approve_requester(requester, admin_user):
    from .notifications import notify_requester_verification

    now = timezone.now()

    requester.verification_status = "Approved"
    requester.verified_at = now
    requester.verified_by = admin_user
    requester.rejected_at = None
    requester.rejected_by = None
    requester.rejection_reason = ""

    requester.save(
        update_fields=[
            "verification_status",
            "verified_at",
            "verified_by",
            "rejected_at",
            "rejected_by",
            "rejection_reason",
        ]
    )

    notify_requester_verification(
        requester,
        approved=True,
    )

    # Registration no longer creates a blood request, so this only matters for
    # older accounts that already have an Open one waiting for approval.
    total_notified = 0

    for need in requester.needs.filter(
        status="Open"
    ):
        total_notified += dispatch_need_to_matching_donors(
            need
        )

    return total_notified








# Rejects a requester account, stores the rejection reason,
# cancels their active blood requests, and sends a notification.
@transaction.atomic
def reject_requester(
    requester,
    admin_user,
    reason,
):
    from .notifications import notify_requester_verification

    now = timezone.now()

    requester.verification_status = "Rejected"
    requester.rejected_at = now
    requester.rejected_by = admin_user
    requester.verified_at = None
    requester.verified_by = None
    requester.rejection_reason = reason

    requester.save(
        update_fields=[
            "verification_status",
            "rejected_at",
            "rejected_by",
            "verified_at",
            "verified_by",
            "rejection_reason",
        ]
    )

    # A rejected requester must not keep donors locked on accepted requests.
    for need in requester.needs.filter(
        status__in=(
            "Open",
            "Donor contacted",
            "Donor accepted",
        )
    ):
        cancel_need(
            need,
            "admin",
        )

    notify_requester_verification(
        requester,
        approved=False,
    )

