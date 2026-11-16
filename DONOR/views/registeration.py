from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.shortcuts import redirect, render
from ..form import DonerForm, RequesterForm
from ..security import rate_limit
from .helpers import registration_blocked











# Handles donor registration, saves the donor account, gets their location,
# creates the login session, and redirects them to the donor dashboard.
@rate_limit("register", limit=10, window=3600)
def register_donor(request):
    if registration_blocked(request):
        messages.info(
            request,
            "You are already logged in. "
            "Please logout first if you want to register a new account.",
        )
        return redirect("index")

    if request.method == "POST":

        form = DonerForm(request.POST)

        if form.is_valid():

            donor = form.save(commit=False)
            donor.password = make_password(form.cleaned_data["password"])
            donor.save()

            # The map location is looked up AFTER the page opens (see
            # refresh_location) so registration never waits for the slow
            # external geocoding service.
            request.session["needs_geocode"] = True
            request.session["donor_id"] = donor.id
            request.session["registration_role"] = "donor"

            messages.success(
                request,
                "Donor registration successful.",
            )

            return redirect("donor_dashboard")

    else:
        form = DonerForm()

    return render(
        request,
        "blood_doner.html",
        {"form": form},
    )








# Handles requester registration, stores the verification application,
# saves the requester's location, creates the session, and sends them
# to the verification-status page until an admin approves the account.
@rate_limit("register", limit=10, window=3600)
def register_requester(request):
    if registration_blocked(request):
        messages.info(
            request,
            "You are already logged in. "
            "Please logout first if you want to register a new account.",
        )
        return redirect("index")

    if request.method == "POST":

        form = RequesterForm(request.POST, request.FILES)

        if form.is_valid():

            requester = form.save(commit=False)
            requester.password = make_password(form.cleaned_data["password"])
            # Always Pending - never trust the client for verification state.
            requester.verification_status = "Pending"
            requester.save()

            # Registration only creates the verification application. The
            # blood request (with its blood group) is created later, once an
            # admin has approved this requester.
            request.session["needs_geocode"] = True
            request.session["requester_id"] = requester.id
            request.session["registration_role"] = "requester"

            if requester.is_attendant:
                # Patient attendants also confirm their email with a one-time
                # code. The uploaded hospital document is still reviewed by an
                # admin - the code alone never approves them.
                from .otp import issue_otp

                ok, message = issue_otp(requester, force=True)
                (messages.success if ok else messages.warning)(request, message)
                return redirect("verify_email")


            # Hospitals / blood banks / NGOs are ready for review right away
            # (attendants are announced once their email code is confirmed).
            from .notifications import notify_staff_new_requester
            notify_staff_new_requester(requester)

            messages.success(
                request,
                "Your registration has been submitted successfully and is "
                "waiting for admin verification.",
            )

            return redirect("requester_verification_status")

    else:
        form = RequesterForm()

    return render(
        request,
        "blood_requester.html",
        {"form": form},
    )

