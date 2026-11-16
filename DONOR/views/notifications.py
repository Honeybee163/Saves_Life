import logging
from django.conf import settings
from django.core.mail import send_mail


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Phone / browser push notifications. Every email below also triggers a push
# (see views/push.py) for people who pressed "Enable notifications". The push
# helpers never raise, so they can never break the email or the page.
# ---------------------------------------------------------------------------
def _push_donor(donor, title, body, **kwargs):
    from .push import push_to_donor
    return push_to_donor(donor, title, body, **kwargs)


def _push_requester(requester, title, body, url=None, **kwargs):
    from .push import push_to_requester
    url = url or (f"/my-requests/{requester.id}/" if requester.is_approved else "/requester-verification/")
    return push_to_requester(requester, title, body, url=url, **kwargs)


# Tells every staff member who enabled notifications that a requester is
# waiting for verification.
def notify_staff_new_requester(requester):
    from .push import push_to_staff
    kind = requester.get_requester_type_display()
    push_to_staff(
        "New requester waiting for approval",
        f"{requester.hospital_name} ({kind}, {requester.city}) needs verification.",
        url=f"/staff/requesters/{requester.id}/",
        tag=f"requester-{requester.id}",
    )












# Sends an email to the donor when a new blood request
# is assigned to them.
def notify_donor_new_request(donor, requester, need):
    """
    Sends an email to the donor when a requester sends them a blood request.

    If sending the email fails (SMTP is down, incorrect credentials, etc.),
    the entire request should not crash. The error is only logged so that
    the user does not see an error page.
    """

    critical = need.urgency == "Critical"

    _push_donor(
        donor,
        f"{'CRITICAL: ' if critical else ''}{need.required_blood_group} blood needed",
        f"{requester.hospital_name}, {requester.city} - {need.required_units} unit(s). "
        f"Tap to accept or reject.",
        url="/donor-dashboard/",
        tag=f"need-{need.id}",
        urgent=critical,
    )

    if not donor.email:
        return

    subject = (
        f"{'[CRITICAL] ' if critical else ''}Blood Connect: New "
        f"{need.required_blood_group} blood request"
    )

    message = (
        f"Hello {donor.name},\n\n"
        + (
            "THIS IS A CRITICAL REQUEST - a patient needs blood urgently. "
            "If you can help, please respond as soon as possible.\n\n"
            if critical
            else ""
        )
        + f"{requester.hospital_name} needs your blood group "
        f"({need.required_blood_group}).\n\n"
        f"Hospital: {requester.hospital_name}\n"
        f"Location: {requester.location_text}, {requester.city}\n"
        f"Units required: {need.required_units}\n"
        f"Urgency: {need.urgency}\n"
        f"Needed by: "
        f"{need.date_and_time.strftime('%d %b %Y, %I:%M %p')}\n\n"
        f"Please log in to Blood Connect and go to your dashboard "
        f"to accept or reject this request.\n\n"
        f"Thank you,\nBlood Connect Team"
    )

    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [donor.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending a new-request email "
            "to donor #%s (%s).",
            donor.id,
            donor.email,
        )














def _site_link(path):
    base = getattr(settings, "SITE_URL", "")
    return f"{base}{path}" if base else ""


# Cooldown-over reminder: "Ab aap dobara donate kar sakte hain."
# Returns True only when the email was really handed to the mail backend, so
# callers can keep the reminder "due" and retry later if SMTP was down.
def send_cooldown_reminder(donor):
    _push_donor(
        donor,
        "You can donate blood again",
        "Your 2-month rest period is over. You will receive matching requests again.",
        tag="cooldown-over",
    )
    if not donor.email:
        return False
    link = _site_link("/donor-dashboard/")
    subject = "Blood Connect: Ab aap dobara donate kar sakte hain"
    message = (
        f"Hello {donor.name},\n\n"
        f"Ab aap dobara donate kar sakte hain.\n"
        f"(You can donate blood again - your 2-month rest period after your "
        f"last donation is over.)\n\n"
        f"You will start receiving matching {donor.blood_grp} blood requests "
        f"again as an 'Available' donor. Thank you for saving lives!\n\n"
        + (f"Your dashboard: {link}\n\n" if link else "")
        + "Blood Connect Team"
    )
    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [donor.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending a cooldown-over reminder "
            "to donor #%s (%s).",
            donor.id,
            donor.email,
        )
        return False
    return True


# Kept under its old name: older code paths call this when a donor's
# availability flag is flipped back to 'Available'.
def notify_donor_availability_restored(donor):
    return send_cooldown_reminder(donor)


# Sends the one-time code a patient attendant must enter to verify their email.
def send_requester_otp(requester, code, valid_minutes):
    if not requester.email:
        return False
    subject = "Blood Connect: your verification code"
    message = (
        f"Hello {requester.contact_name or 'there'},\n\n"
        f"Your Blood Connect verification code is: {code}\n\n"
        f"It is valid for {valid_minutes} minutes. Please do not share it "
        f"with anyone.\n\n"
        f"If you did not create this account, you can ignore this email.\n\n"
        f"Blood Connect Team"
    )
    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [requester.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending an OTP email to requester #%s (%s).",
            requester.id,
            requester.email,
        )
        return False
    return True


# Tells the requester that nobody accepted in time and the request has closed.
def notify_requester_need_expired(need):
    requester = need.requester
    _push_requester(
        requester,
        f"Your {need.required_blood_group} blood request expired",
        "No donor accepted in time. Please create a new request if you still need blood.",
        url=f"/requester/{requester.id}/new-request/",
        tag=f"need-{need.id}",
    )
    if not requester.email:
        return
    link = _site_link(f"/requester/{requester.id}/new-request/")
    subject = (
        f"Blood Connect: your {need.required_blood_group} blood request "
        f"has expired"
    )
    message = (
        f"Hello {requester.contact_name or requester.hospital_name},\n\n"
        f"Your request for {need.required_units} unit(s) of "
        f"{need.required_blood_group} blood"
        f"{' for ' + need.patient_name if need.patient_name else ''} was "
        f"created on {need.created_at:%d %b %Y} and no donor "
        f"accepted it within the time limit, so it has closed automatically. "
        f"Donors will not be contacted about it any more.\n\n"
        f"If you still need blood, please create a new request"
        f"{': ' + link if link else ''}. You can also contact a blood bank "
        f"directly in an emergency.\n\n"
        f"Blood Connect Team"
    )
    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [requester.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending an expiry email to requester #%s (%s).",
            requester.id,
            requester.email,
        )


# Sends an email to the requester informing them whether
# their registration was approved or rejected by an admin.
def notify_requester_verification(requester, approved):
    _push_requester(
        requester,
        "Account approved" if approved else "Registration not approved",
        "You can now create blood requests." if approved
        else "Open Blood Connect to see the reason.",
        tag="verification",
    )
    if not requester.email:
        return

    if approved:
        subject = (
            "Blood Connect: Requester account approved"
        )

        message = (
            f"Hello {requester.hospital_name},\n\n"
            "Your requester registration has been verified. "
            "You can now log in and use the Blood Connect requester "
            "features.\n\n"
            "Thank you,\nBlood Connect Team"
        )

    else:
        reason = (
            requester.rejection_reason
            or "No additional reason was provided."
        )

        subject = (
            "Blood Connect: Requester registration was not approved"
        )

        message = (
            f"Hello {requester.hospital_name},\n\n"
            "Your requester registration was not approved.\n\n"
            f"Reason: {reason}\n\n"
            "You can log in to view this status. If you believe this "
            "was a mistake, please contact support with a valid proof "
            "document.\n\n"
            "Blood Connect Team"
        )

    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [requester.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending a verification email "
            "to requester #%s (%s).",
            requester.id,
            requester.email,
        )


# Sends an email to a donor when the requester cancels a request the donor
# had accepted: blood is already arranged, thank the donor, and tell them
# they are available for donation again.
def notify_donor_request_cancelled_by_requester(donor, requester, need):
    _push_donor(
        donor,
        "Blood is already arranged - thank you",
        f"{requester.hospital_name} cancelled the request you accepted.",
        tag=f"need-{need.id}" if need else None,
    )
    if not donor.email:
        return

    if donor.unavailability_reason() is None:
        availability_line = (
            "You are available for blood donation, and you will keep "
            "receiving new requests that match your blood group."
        )
    else:
        availability_line = (
            "No donation was recorded for this request, so no "
            "waiting period has been applied because of it."
        )

    subject = "Blood Connect: Blood is already arranged - thank you"

    message = (
        f"Hello {donor.name},\n\n"
        f"Blood has already been arranged for the request from "
        f"{requester.hospital_name}"
        f"{' (' + str(need.required_blood_group) + ')' if need else ''}.\n"
        f"Thank you for your acceptance - we truly appreciate your "
        f"willingness to help.\n\n"
        f"{availability_line}\n\n"
        f"Thank you,\nBlood Connect Team"
    )

    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [donor.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending a request-cancelled "
            "email to donor #%s (%s).",
            donor.id,
            donor.email,
        )


# Sends an email to a donor after the requester confirmed that the donation
# happened: thank them and tell them they are unavailable for 2 months.
def notify_donor_donation_recorded(donor, requester, donation_date, available_from):
    _push_donor(
        donor,
        "Thank you for donating blood",
        f"{requester.hospital_name} confirmed your donation. "
        f"You can donate again from {available_from:%d %b %Y}.",
        url="/donor-history/",
        tag="donation-recorded",
    )
    if not donor.email:
        return

    subject = "Blood Connect: Thank you for donating blood"

    message = (
        f"Hello {donor.name},\n\n"
        f"{requester.hospital_name} has confirmed your blood donation on "
        f"{donation_date:%d %b %Y}. Thank you for saving a life!\n\n"
        f"To keep you healthy, you are unavailable for blood donation "
        f"for 2 months, until {available_from:%d %b %Y}. You will not "
        f"receive new blood requests during this time, and we will let "
        f"you know when you are available again.\n\n"
        f"Blood Connect Team"
    )

    try:
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [donor.email],
            fail_silently=False,
        )
    except Exception:
        logger.exception(
            "Error occurred while sending a donation-recorded "
            "email to donor #%s (%s).",
            donor.id,
            donor.email,
        )
