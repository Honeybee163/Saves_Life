import calendar
import uuid
from datetime import date, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


BLOOD_GROUPS = (
    ('A+', 'A+'), ('A-', 'A-'), ('B+', 'B+'), ('B-', 'B-'),
    ('AB+', 'AB+'), ('AB-', 'AB-'), ('O+', 'O+'), ('O-', 'O-'),
)

PROOF_TYPES = (
    ('employee_id', 'Work / Employee ID'),
    ('driving_license', 'Driving License'),
    ('cnic', 'CNIC / National ID'),
    ('hospital_license', 'Hospital / Blood bank license'),
    ('ngo_registration', 'NGO registration certificate'),
    ('other', 'Other accepted document'),
    # Documents a patient attendant can show to prove the patient is really in
    # hospital and blood is really needed.
    ('hospital_admission', 'Hospital admission slip / patient file'),
    ('doctor_blood_slip', "Doctor's blood requirement slip"),
    ('hospital_letter', 'Hospital / blood bank request letter'),
)

# Only these are accepted from a Patient Attendant: the document has to come
# from the hospital, not just be any ID card.
ATTENDANT_PROOF_TYPES = ('hospital_admission', 'doctor_blood_slip', 'hospital_letter')

# How urgent a blood request is. Critical alerts the most donors immediately
# and keeps widening the circle fastest (see settings.DISPATCH_WAVES).
URGENCY_CHOICES = (
    ('Normal', 'Normal'),
    ('Urgent', 'Urgent'),
    ('Critical', 'Critical'),
)

# Who is asking for blood. Each type gets its own registration rules and
# dashboard wording:
#   attendant - a patient's family member; no paperwork, verified by email OTP.
#   hospital  - blood bank / hospital; proof document + admin approval.
#   ngo       - NGO / welfare organisation; proof document + admin approval.
REQUESTER_TYPES = (
    ('attendant', 'Patient Attendant'),
    ('hospital', 'Blood Bank / Hospital'),
    ('ngo', 'NGO'),
)
ORGANIZATION_TYPES = ('hospital', 'ngo')

VERIFICATION_STATUSES = (
    ('Pending', 'Pending'),
    ('Approved', 'Approved'),
    ('Rejected', 'Rejected'),
)

PROOF_ALLOWED_EXTENSIONS = ('pdf', 'jpg', 'jpeg', 'png', 'webp')
PROOF_MAX_BYTES = 5 * 1024 * 1024

# A donor must rest this many calendar months between two donations.
DONATION_COOLDOWN_MONTHS = 2


def add_months(start_date, months=DONATION_COOLDOWN_MONTHS):
    """Add calendar months (5 Oct -> 5 Dec). Clamps to the last day of shorter months."""
    month_index = start_date.month - 1 + months
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


NOT_VERIFIED_MESSAGE = 'Requester verification is required before creating a blood request.'


def requester_proof_path(instance, filename):
    """Store proof documents under an unguessable name (never the user's filename)."""
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'bin'
    return f'requester_proofs/{uuid.uuid4().hex}.{extension}'


class Doner(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField(max_length=100, unique=True)
    phone = models.CharField(max_length=20, null=True, blank=True)
    password = models.CharField(max_length=128, default='')
    city = models.CharField(max_length=100)
    blood_grp = models.CharField(choices=BLOOD_GROUPS, max_length=5)
    gender = models.CharField(null=True, blank=True, choices=(('M', 'Male'), ('F', 'Female'), ('O', 'Other')), max_length=1)
    age = models.IntegerField(null=True, blank=True)
    last_donation_date = models.DateField(null=True, blank=True)
    donor_availability = models.CharField(
        choices=(('Available', 'Available'), ('Temporarily unavailable', 'Temporarily unavailable'), ('Not accepting requests', 'Not accepting requests')),
        max_length=50, default='Available'
    )
    # Next available date after a confirmed donation (2 calendar months).
    unavailable_until = models.DateField(null=True, blank=True)
    # Day on which we owe the donor a "you can donate again" email. Set when a
    # donation is recorded, cleared once the email has really been sent.
    cooldown_reminder_due_on = models.DateField(null=True, blank=True)
    approximate_location = models.CharField(max_length=200)
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)

    def __str__(self):
        return f'{self.name} - {self.blood_grp}'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Remember the loaded value so save() can tell when it really changed.
        self._loaded_last_donation_date = self.last_donation_date

    def apply_donation_cooldown(self, today=None):
        """
        Derive the cooldown fields from `last_donation_date` (donation + 2 months).

          * cooldown_reminder_due_on - the day the "you can donate again" email
            is owed. Only set when that day is still in the future, so a donor
            who donated long ago does not get a pointless email.
          * unavailable_until / donor_availability - the donor is not offered to
            requesters until the rest period is over (see eligible_donors()).
        """
        if not self.last_donation_date:
            return
        today = today or timezone.localdate()
        next_date = add_months(self.last_donation_date)
        if next_date > today:
            self.cooldown_reminder_due_on = next_date
            self.unavailable_until = next_date
            if self.donor_availability == 'Available':
                self.donor_availability = 'Temporarily unavailable'
        else:
            self.cooldown_reminder_due_on = None

    def save(self, *args, **kwargs):
        # Only recalculate when the donation date is new or was edited, and not
        # for partial saves (update_fields) done by the matching service, which
        # sets these fields itself.
        if kwargs.get('update_fields') is None and (
            self._state.adding
            or self.last_donation_date != self._loaded_last_donation_date
        ):
            self.apply_donation_cooldown()
        super().save(*args, **kwargs)
        self._loaded_last_donation_date = self.last_donation_date

    # ------------------------------------------------------------------
    # Availability (single source of truth lives in `eligible_donors()`)
    # ------------------------------------------------------------------
    def has_active_accepted_request(self):
        """Rule A: donor accepted a request and has not donated / cancelled yet."""
        return self.blood_requests.filter(status='Accepted').exists()

    def unavailability_reason(self, today=None):
        """Return None when the donor may receive/appear for new requests,
        otherwise a short human-readable reason. Mirrors `eligible_donors()`."""
        today = today or timezone.localdate()
        if self.has_active_accepted_request():
            return 'Accepted a request - donation not completed yet'
        if self.unavailable_until and self.unavailable_until > today:
            return f'Post-donation cooldown until {self.unavailable_until:%d %b %Y}'
        if self.donor_availability == 'Not accepting requests':
            return 'Not accepting requests'
        if self.donor_availability == 'Temporarily unavailable' and not (
            self.unavailable_until and self.unavailable_until <= today
        ):
            return 'Temporarily unavailable'
        return None

    @property
    def is_available_now(self):
        return self.unavailability_reason() is None


def eligible_donors(blood_group=None, today=None):
    """
    Donors who may receive a NEW blood request and may be shown to requesters
    (including the map). This is the one place the availability rules live:

      A. active accepted request (not donated, not cancelled)  -> unavailable
      B. donated and the 2-month cooldown has not expired       -> unavailable
      C. request cancelled/rejected and donor has not donated   -> available
      D. cooldown expired                                       -> available

    It is derived from the data (not from a flag that must be kept in sync), so
    an expired cooldown or a cancelled request takes effect immediately.
    """
    today = today or timezone.localdate()
    queryset = Doner.objects.all()
    if blood_group:
        queryset = queryset.filter(blood_grp=blood_group)
    return (
        queryset
        # Rule A
        .exclude(blood_requests__status='Accepted')
        # Rule B (cooldown still running) / Rule D (cooldown over)
        .filter(Q(unavailable_until__isnull=True) | Q(unavailable_until__lte=today))
        # Donor's own switch; a lapsed 'Temporarily unavailable' counts as available again
        .filter(
            Q(donor_availability='Available')
            | Q(donor_availability='Temporarily unavailable', unavailable_until__lte=today)
        )
    )


class Requester(models.Model):
    # A requester is the hospital/person profile created at registration
    # (email, phone, hospital, city, proof, password). Blood needs live in
    # RequesterNeed and can only be created after admin approval.
    email = models.EmailField(max_length=100, unique=True, default='')
    password = models.CharField(max_length=128, default='')
    phone = models.CharField(max_length=20, null=True, blank=True)
    # For attendants this is the hospital the patient is admitted to; for
    # hospitals / blood banks / NGOs it is the organisation's own name.
    hospital_name = models.CharField(max_length=100)
    city = models.CharField(max_length=100)

    requester_type = models.CharField(
        choices=REQUESTER_TYPES, max_length=20, default='hospital',
    )
    # Person to ask for (attendant's own name / organisation's contact person).
    contact_name = models.CharField(max_length=100, blank=True)

    # --- Email OTP (patient attendants). Only a hash of the code is stored.
    email_verified = models.BooleanField(default=False)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    otp_hash = models.CharField(max_length=64, blank=True)
    otp_expires_at = models.DateTimeField(null=True, blank=True)
    otp_sent_at = models.DateTimeField(null=True, blank=True)
    otp_attempts = models.PositiveSmallIntegerField(default=0)

    # --- Deprecated: no longer collected at registration. Kept (optional) so
    # --- existing rows and history are not lost; blood details now belong to
    # --- RequesterNeed.
    required_blood_group = models.CharField(choices=BLOOD_GROUPS, max_length=5, blank=True)
    required_units = models.PositiveIntegerField(default=1)
    hospital_address = models.CharField(max_length=200, blank=True)
    date_and_time = models.DateTimeField(null=True, blank=True)
    urgency = models.CharField(choices=URGENCY_CHOICES, max_length=10, default='Normal')
    patient_name = models.CharField(max_length=100, null=True, blank=True)
    request_status = models.CharField(
        choices=(('Open', 'Open'), ('Donor contacted', 'Donor contacted'), ('Donor accepted', 'Donor accepted'), ('Fulfilled', 'Fulfilled'), ('Cancelled', 'Cancelled'), ('Expired', 'Expired')),
        max_length=20, default='Open'
    )

    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    # --- Verification
    verification_status = models.CharField(
        choices=VERIFICATION_STATUSES,
        max_length=20,
        default='Pending',
    )
    proof_type = models.CharField(choices=PROOF_TYPES, max_length=30, blank=True)
    proof_document = models.FileField(upload_to=requester_proof_path, blank=True)
    rejection_reason = models.TextField(blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_requesters',
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='rejected_requesters',
    )

    def __str__(self):
        return f'{self.hospital_name} - requester #{self.pk}'

    @property
    def is_approved(self):
        return self.verification_status == 'Approved'

    @property
    def is_attendant(self):
        return self.requester_type == 'attendant'

    @property
    def is_organization(self):
        return self.requester_type in ORGANIZATION_TYPES

    @property
    def needs_email_otp(self):
        """Attendants must prove they own the email before they can ask for blood."""
        return self.is_attendant and not self.email_verified

    @property
    def location_text(self):
        """What we geocode / show for the hospital (address is no longer collected)."""
        return self.hospital_address or self.hospital_name


class RequesterNeed(models.Model):
    STATUS_CHOICES = (
        ('Open', 'Open'), ('Donor contacted', 'Donor contacted'),
        ('Donor accepted', 'Donor accepted'), ('Fulfilled', 'Fulfilled'),
        ('Cancelled', 'Cancelled'), ('Expired', 'Expired'),
    )
    requester = models.ForeignKey(Requester, on_delete=models.CASCADE, related_name='needs')
    required_blood_group = models.CharField(choices=BLOOD_GROUPS, max_length=5)
    required_units = models.PositiveIntegerField(default=1)
    date_and_time = models.DateTimeField()
    urgency = models.CharField(choices=URGENCY_CHOICES, max_length=10, default='Normal')
    patient_name = models.CharField(max_length=100, null=True, blank=True)
    status = models.CharField(choices=STATUS_CHOICES, max_length=20, default='Open')
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    # If no donor has accepted by this moment the request expires on its own
    # (6h for Urgent/Critical, 12h for Normal - see settings.NEED_EXPIRY_HOURS).
    # NULL = never expires (requests created before this feature existed).
    expires_at = models.DateTimeField(null=True, blank=True)
    expired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.requester.hospital_name} - {self.required_blood_group} - {self.required_units} unit(s)'

    @staticmethod
    def expiry_hours_for(urgency):
        hours = getattr(settings, 'NEED_EXPIRY_HOURS', {})
        return hours.get(urgency, hours.get('Normal', 12))

    @property
    def is_past_expiry(self):
        """True when the answer window has closed and nobody has accepted yet."""
        return (
            self.status in ('Open', 'Donor contacted')
            and self.expires_at is not None
            and timezone.now() >= self.expires_at
        )

    @property
    def is_active(self):
        return self.status in ('Open', 'Donor contacted', 'Donor accepted')

    def clean(self):
        super().clean()
        if self._state.adding and self.requester_id and not self.requester.is_approved:
            raise ValidationError(NOT_VERIFIED_MESSAGE)

    def save(self, *args, **kwargs):
        # Last line of defence: no code path (view, admin, shell) can create a
        # blood request for a requester that has not been approved.
        if self._state.adding and not self.requester.is_approved:
            raise ValidationError(NOT_VERIFIED_MESSAGE)
        if self._state.adding and self.expires_at is None:
            self.expires_at = timezone.now() + timedelta(
                hours=self.expiry_hours_for(self.urgency)
            )
        super().save(*args, **kwargs)


class BloodRequest(models.Model):
    STATUS_CHOICES = (
        ('Pending', 'Pending'),
        ('Accepted', 'Accepted'),
        ('Rejected', 'Rejected'),
        ('Cancelled', 'Cancelled'),
        ('Completed', 'Completed'),
    )
    requester = models.ForeignKey(Requester, on_delete=models.CASCADE, related_name='blood_requests')
    donor = models.ForeignKey(Doner, on_delete=models.CASCADE, related_name='blood_requests')
    need = models.ForeignKey(RequesterNeed, on_delete=models.CASCADE, related_name='donor_requests', null=True, blank=True)
    message = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='Pending')
    created_at = models.DateTimeField(auto_now_add=True)
    responded_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.CharField(
        max_length=20,
        blank=True,
        choices=(('donor', 'Donor'), ('requester', 'Requester'), ('admin', 'Admin'), ('system', 'System')),
    )
    # Set only when an admin confirms the blood was actually donated.
    completed_at = models.DateTimeField(null=True, blank=True)
    donation_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['need', 'donor'],
                name='uniq_bloodrequest_need_donor',
                condition=models.Q(need__isnull=False),
            ),
        ]

    def __str__(self):
        return f'{self.requester} -> {self.donor} ({self.status})'


class PushSubscription(models.Model):
    """
    One browser/phone that allowed notifications (Web Push).

    A subscription belongs to exactly one account at a time: a donor, a
    requester or a staff (admin) user. `endpoint` is unique per browser, so if
    somebody else logs in on the same phone the row simply moves to them.
    """
    AUDIENCE_CHOICES = (
        ('donor', 'Donor'),
        ('requester', 'Requester'),
        ('staff', 'Staff'),
    )
    audience = models.CharField(max_length=10, choices=AUDIENCE_CHOICES)
    donor = models.ForeignKey(Doner, null=True, blank=True, on_delete=models.CASCADE, related_name='push_subscriptions')
    requester = models.ForeignKey(Requester, null=True, blank=True, on_delete=models.CASCADE, related_name='push_subscriptions')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='push_subscriptions')

    endpoint = models.TextField()
    # SHA-256 of the endpoint: a fixed-length column that can carry the UNIQUE
    # constraint (endpoints are long URLs).
    endpoint_hash = models.CharField(max_length=64, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        owner = self.donor or self.requester or self.user
        return f'{self.audience} push subscription ({owner})'

    @property
    def subscription_info(self):
        return {
            'endpoint': self.endpoint,
            'keys': {'p256dh': self.p256dh, 'auth': self.auth},
        }
