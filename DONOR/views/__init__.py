# views/__init__.py

# ---------------------------------------------------------
# General views
# ---------------------------------------------------------
from .general import index


# ---------------------------------------------------------
# Registration views
# ---------------------------------------------------------
from .registeration import (
    register_donor,
    register_requester,
)


# ---------------------------------------------------------
# Auth views (login / logout)
# ---------------------------------------------------------
from .auth import (
    login_view,
    logout_view,
    requester_verification_status,
)


# ---------------------------------------------------------
# Email OTP (patient attendants)
# ---------------------------------------------------------
from .otp import verify_email



# ---------------------------------------------------------
# Password reset views
# ---------------------------------------------------------
from .password_reset import (
    forgot_password,
    reset_password,
)



# ---------------------------------------------------------
# Requester views
# ---------------------------------------------------------
from .requester import (
    new_request,
    get_donors,
    get_donors_for_need,
    contact_donor,
    requester_requests,
    cancel_need,
    complete_donation_by_requester,
)


# ---------------------------------------------------------
# Donor views
# ---------------------------------------------------------
from .donor import (
    donor_dashboard,
    donor_request_action,
    cancel_blood_request,
)


# ---------------------------------------------------------
# Donor history, badges and certificate
# ---------------------------------------------------------
from .history import (
    donor_history,
    donor_certificate,
)


# ---------------------------------------------------------
# Scheduled jobs (cron) and staff analytics
# ---------------------------------------------------------
from .cron import cron_maintenance
from .analytics import staff_analytics


# ---------------------------------------------------------
# Chatbot views
# ---------------------------------------------------------
from .chatbot_view import (
    chatbot_ask,
    chatbot_ask_stream,
)


# ---------------------------------------------------------
# Staff panel views
# ---------------------------------------------------------
from .staff_panel import (
    staff_login,
    staff_logout,
    staff_dashboard,
    staff_requesters,
    staff_requester_detail,
    staff_requester_approve,
    staff_requester_reject,
    staff_donor_requests,
    staff_donor_request_cancel,
    staff_needs,
    staff_need_cancel,
    staff_donors,
)
