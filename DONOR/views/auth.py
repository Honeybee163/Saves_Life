from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from ..security import is_limited, rate_limit
from ..form import LoginForm
from ..models import Doner, Requester
from .helpers import is_logged_in






# Handles user login for both donor and requester accounts.
# It validates the login credentials and redirects the user
# according to their role and verification status.
@rate_limit("login", limit=10, window=60)
def login_view(request):
    if is_logged_in(request):
        if request.session.get("registration_role") == "donor":
            return redirect("donor_dashboard")

        requester_id = request.session.get("requester_id")
        requester = Requester.objects.filter(id=requester_id).first()

        if requester and requester.verification_status != "Approved":
            return redirect("requester_verification_status")

        return redirect(
            "requester_requests",
            requester_id=requester_id,
        )

    if request.method == "POST":
        form = LoginForm(request.POST)

        if form.is_valid():
            role = form.cleaned_data["role"]
            identifier = form.cleaned_data["email"].strip()
            raw_password = form.cleaned_data["password"]

            # Brute-force guard for one account, whatever IP the attempts come from.
            if is_limited("login-account", f"{role}:{identifier.lower()}", 8, 300):
                messages.error(
                    request,
                    "Too many failed attempts for this account. Please wait a few minutes and try again.",
                )
                return render(request, "login.html", {"form": form}, status=429)

            if role == "donor":
                account = Doner.objects.filter(
                    email__iexact=identifier
                ).first()
            else:
                account = Requester.objects.filter(
                    email__iexact=identifier
                ).first()

            valid = (
                account is not None
                and account.password
                and check_password(raw_password, account.password)
            )

            if not valid:
                messages.error(
                    request,
                    "Incorrect email/phone or password. Please try again.",
                )
                return render(request, "login.html", {"form": form})

            request.session.flush()

            if role == "donor":
                request.session["donor_id"] = account.id
                request.session["registration_role"] = "donor"
                messages.success(request, f"Welcome back, {account.name}!")
                return redirect("donor_dashboard")

            request.session["requester_id"] = account.id
            request.session["registration_role"] = "requester"

            if account.verification_status == "Pending":
                messages.info(
                    request,
                    "Your requester registration is pending admin verification.",
                )
                return redirect("requester_verification_status")

            if account.verification_status == "Rejected":
                messages.error(
                    request,
                    "Your requester registration was rejected. "
                    + (account.rejection_reason or ""),
                )
                return redirect("requester_verification_status")

            messages.success(request, f"Welcome back, {account.hospital_name}!")
            return redirect("requester_requests", requester_id=account.id)

    else:
        form = LoginForm()

    return render(request, "login.html", {"form": form})










# Logs the currently logged-in user out by clearing their session
# and then redirects them back to the home/index page.
@require_POST
def logout_view(request):
    request.session.flush()
    messages.success(request, "You have been logged out.")
    return redirect("index")









# Shows the requester's verification status.
# It redirects unregistered users to registration and approved
# requesters directly to their requests page.
def requester_verification_status(request):
    requester_id = request.session.get("requester_id")

    if not requester_id:
        messages.info(request, "Please register as a requester first.")
        return redirect("register_requester")

    requester = get_object_or_404(Requester, id=requester_id)

    if requester.verification_status == "Approved":
        return redirect("requester_requests", requester_id=requester.id)

    if requester.needs_email_otp and requester.verification_status == "Pending":
        return redirect("verify_email")


    return render(
        request,
        "requester_verification_status.html",
        {"requester": requester},
    )
