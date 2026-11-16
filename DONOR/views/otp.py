"""
Email OTP verification for patient attendants.

An attendant registers with a hospital document (admission slip, doctor's blood
slip or hospital request letter), name, phone and email. The 6-digit code we
email only proves the address is real and reachable - it does NOT approve
anyone. An admin must review the hospital document before the attendant can
create blood requests. Hospitals, blood banks and NGOs use the same
proof-document + admin-approval path.

Only an HMAC of the code is stored, codes expire, attempts are capped and
resending is rate limited.
"""
import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from ..models import Requester
from ..security import rate_limit
from .notifications import send_requester_otp


def _hash_code(requester_id, code):
    key = settings.SECRET_KEY.encode()
    return hmac.new(key, f"{requester_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _new_code():
    length = getattr(settings, "OTP_LENGTH", 6)
    return f"{secrets.randbelow(10 ** length):0{length}d}"


def mask_email(email):
    name, _, domain = (email or "").partition("@")
    if not domain:
        return email
    return f"{name[:2]}{'*' * max(len(name) - 2, 1)}@{domain}"


def issue_otp(requester, force=False):
    """Create and email a fresh code. Returns (ok, message)."""
    now = timezone.now()
    resend_after = getattr(settings, "OTP_RESEND_SECONDS", 60)

    if (
        not force
        and requester.otp_sent_at
        and (now - requester.otp_sent_at).total_seconds() < resend_after
    ):
        wait = int(resend_after - (now - requester.otp_sent_at).total_seconds()) + 1
        return False, f"Please wait {wait} seconds before asking for a new code."

    code = _new_code()
    minutes = getattr(settings, "OTP_VALID_MINUTES", 10)

    requester.otp_hash = _hash_code(requester.pk, code)
    requester.otp_expires_at = now + timedelta(minutes=minutes)
    requester.otp_sent_at = now
    requester.otp_attempts = 0
    requester.save(
        update_fields=["otp_hash", "otp_expires_at", "otp_sent_at", "otp_attempts"]
    )

    if not send_requester_otp(requester, code, minutes):
        return False, "We could not send the email right now. Please try again in a minute."

    return True, f"A {len(code)}-digit code was sent to {mask_email(requester.email)}."


def check_otp(requester, submitted):
    """Validate a submitted code. Marks the email verified on success."""
    if requester.email_verified:
        return True, "Your email is already verified."

    max_attempts = getattr(settings, "OTP_MAX_ATTEMPTS", 5)
    now = timezone.now()
    submitted = "".join(ch for ch in (submitted or "") if ch.isdigit())

    if not requester.otp_hash or not requester.otp_expires_at:
        return False, "Please request a verification code first."

    if now >= requester.otp_expires_at:
        return False, "This code has expired. Please request a new one."

    if requester.otp_attempts >= max_attempts:
        return False, "Too many wrong attempts. Please request a new code."

    if not hmac.compare_digest(requester.otp_hash, _hash_code(requester.pk, submitted)):
        requester.otp_attempts += 1
        requester.save(update_fields=["otp_attempts"])
        left = max_attempts - requester.otp_attempts
        if left <= 0:
            return False, "Too many wrong attempts. Please request a new code."
        return False, f"That code is not correct. {left} attempt{'s' if left != 1 else ''} left."

    requester.email_verified = True
    requester.email_verified_at = now
    requester.otp_hash = ""
    requester.otp_expires_at = None
    requester.otp_attempts = 0
    # The code only proves the email address is real. It never approves the
    # requester: an admin still has to check the hospital document.
    requester.save(
        update_fields=[
            "email_verified", "email_verified_at",
            "otp_hash", "otp_expires_at", "otp_attempts",
        ]
    )
    if requester.verification_status == "Approved":
        return True, "Email verified."
    # The attendant is now ready for the admin to review their document.
    from .notifications import notify_staff_new_requester
    notify_staff_new_requester(requester)
    return True, (
        "Email verified. Our team will now check your hospital document - "
        "you will get an email once it is approved."
    )


@rate_limit("otp", limit=15, window=600)
def verify_email(request):
    """Page where a patient attendant enters the emailed code."""
    requester_id = request.session.get("requester_id")
    if not requester_id:
        messages.info(request, "Please register or log in as a requester first.")
        return redirect("login")

    requester = Requester.objects.filter(id=requester_id).first()
    if requester is None:
        request.session.flush()
        return redirect("login")

    if not requester.is_attendant or requester.email_verified:
        return redirect("requester_verification_status")

    if request.method == "POST":
        if request.POST.get("action") == "resend":
            ok, message = issue_otp(requester)
            (messages.success if ok else messages.error)(request, message)
            return redirect("verify_email")

        ok, message = check_otp(requester, request.POST.get("code"))
        if ok:
            messages.success(request, message)
            return redirect("requester_verification_status")
        messages.error(request, message)
        return redirect("verify_email")

    # First visit with no code issued yet (e.g. logged in later): send one.
    if not requester.otp_hash:
        ok, message = issue_otp(requester)
        (messages.info if ok else messages.error)(request, message)

    return render(
        request,
        "verify_email.html",
        {
            "requester": requester,
            "masked_email": mask_email(requester.email),
            "otp_length": getattr(settings, "OTP_LENGTH", 6),
            "valid_minutes": getattr(settings, "OTP_VALID_MINUTES", 10),
        },
    )
