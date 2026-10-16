import hashlib
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.core import signing
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.urls import reverse

from ..form import ForgotPasswordForm, SetNewPasswordForm
from ..models import Doner, Requester
from ..security import rate_limit


logger = logging.getLogger(__name__)

RESET_SALT = "blood-connect-password-reset"
RESET_LINK_MAX_AGE = 60 * 60  # link 1 ghante tak valid rahega

INVALID_LINK_MESSAGE = (
    "This password reset link is invalid or has expired. "
    "Please request a new one."
)


def _model_for_role(role):
    return Doner if role == "donor" else Requester


def _fingerprint(account):
    """
    Current password hash ka chhota sa fingerprint. Password badalte hi
    ye badal jata hai, is liye purana link dobara use nahi ho sakta
    (link one-time hota hai).
    """
    return hashlib.sha256(account.password.encode()).hexdigest()[:20]


def _make_token(role, account):
    return signing.dumps(
        {"r": role, "i": account.pk, "f": _fingerprint(account)},
        salt=RESET_SALT,
    )


def _account_from_token(token):
    """Valid token par account return karta hai, warna None."""
    try:
        data = signing.loads(
            token,
            salt=RESET_SALT,
            max_age=RESET_LINK_MAX_AGE,
        )
        role = data["r"]
        if role not in ("donor", "requester"):
            return None, None
        account = _model_for_role(role).objects.filter(pk=data["i"]).first()
    except (signing.BadSignature, KeyError, TypeError):
        return None, None

    if account is None or data.get("f") != _fingerprint(account):
        return None, None

    return role, account





def _send_reset_email(request, role, account):
    token = _make_token(role, account)
    link = request.build_absolute_uri(
        reverse("reset_password", args=[token])
    )
    display_name = (
        account.name if role == "donor" else account.hospital_name
    )

    message = (
        f"Hello {display_name},\n\n"
        f"We received a request to reset the password for your "
        f"Blood Connect account.\n\n"
        f"Click the link below to set a new password "
        f"(this link is valid for 1 hour):\n{link}\n\n"
        f"If you did not make this request, please ignore this email "
        f"- your password will not be changed.\n\n"
        f"Thank you,\nBlood Connect Team"
    )

    try:
        send_mail(
            "Blood Connect: Reset your password",
            message,
            settings.DEFAULT_FROM_EMAIL,
            [account.email],
            fail_silently=False,
        )
    except Exception:
        # If the email fails, the user should not see an error page.
        logger.exception(
            "Error occurred while sending password reset email (%s #%s).",
            role,
            account.pk,
        )





# Step 1: user apna email enter karta hai aur reset link mail par aata hai.
@rate_limit("forgot", limit=5, window=600)
def forgot_password(request):
    if request.method == "POST":
        form = ForgotPasswordForm(request.POST)

        if form.is_valid():
            role = form.cleaned_data["role"]
            email = form.cleaned_data["email"].strip()

            account = _model_for_role(role).objects.filter(
                email__iexact=email
            ).first()

            if account and account.email:
                _send_reset_email(request, role, account)

            # Hamesha same message: bahar se ye pata na chale ke
            # kaunsa email registered hai aur kaunsa nahi.
            messages.success(
                request,
                "If an account exists for that email, a password reset "
                "link has been sent. Please check your inbox (and spam).",
            )
            return redirect("login")
    else:
        form = ForgotPasswordForm()

    return render(request, "forgot_password.html", {"form": form})


# Step 2: mail wale link se aakar user naya password set karta hai.
@rate_limit("reset", limit=10, window=600)
def reset_password(request, token):
    role, account = _account_from_token(token)

    if account is None:
        messages.error(request, INVALID_LINK_MESSAGE)
        return redirect("forgot_password")

    if request.method == "POST":
        form = SetNewPasswordForm(request.POST)

        if form.is_valid():
            account.password = make_password(
                form.cleaned_data["password"]
            )
            account.save(update_fields=["password"])

            messages.success(
                request,
                "Your password has been reset. You can now log in.",
            )
            return redirect("login")
    else:
        form = SetNewPasswordForm()

    return render(request, "reset_password.html", {"form": form})
