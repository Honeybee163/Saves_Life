import json
import shutil
import tempfile
from datetime import date, timedelta
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core import mail
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .form import RequesterForm
from .models import (
    NOT_VERIFIED_MESSAGE,
    BloodRequest,
    Doner,
    Requester,
    RequesterNeed,
    eligible_donors,
)
from .views.helpers import add_months, ensure_requester_coordinates
from .views.matching import (
    accept_donor_request,
    approve_requester,
    cancel_donor_request,
    cancel_need,
    complete_donation,
    dispatch_need_to_matching_donors,
    reject_requester,
)

PASSWORD = 'T3st-Pass-Word!9'
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 64
TEMP_MEDIA = tempfile.mkdtemp(prefix='bc_test_media_')


def today():
    return timezone.localdate()


def fake_location(lat=31.5204, lon=74.3587):
    return SimpleNamespace(latitude=lat, longitude=lon)


@override_settings(
    MEDIA_ROOT=TEMP_MEDIA,
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],  # tests only: much faster
)
class BaseCase(TestCase):
    """Common helpers. Geocoding is mocked so no test touches the network."""

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TEMP_MEDIA, ignore_errors=True)

    def setUp(self):
        patcher = mock.patch('DONOR.views.helpers.geocode', return_value=fake_location())
        self.geocode = patcher.start()
        self.addCleanup(patcher.stop)
        self._n = 0

    # ---- factories -------------------------------------------------------
    def donor(self, name=None, blood='O+', **extra):
        self._n += 1
        defaults = dict(
            name=name or f'Donor {self._n}',
            email=f'donor{self._n}@example.com',
            password=make_password(PASSWORD),
            city='Lahore',
            blood_grp=blood,
            approximate_location='Johar Town, Lahore',
            latitude=31.46,
            longitude=74.27,
        )
        defaults.update(extra)
        return Doner.objects.create(**defaults)

    def requester(self, status='Approved', **extra):
        self._n += 1
        defaults = dict(
            email=f'hospital{self._n}@example.com',
            password=make_password(PASSWORD),
            phone='03001234567',
            hospital_name=f'Hospital {self._n}',
            city='Lahore',
            proof_type='employee_id',
            verification_status=status,
            latitude=31.52,
            longitude=74.35,
        )
        defaults.update(extra)
        return Requester.objects.create(**defaults)

    def need(self, requester, blood='O+', units=1, **extra):
        defaults = dict(
            requester=requester,
            required_blood_group=blood,
            required_units=units,
            date_and_time=timezone.now() + timedelta(days=1),
            urgency='Normal',
        )
        defaults.update(extra)
        return RequesterNeed.objects.create(**defaults)

    def donor_request(self, need, donor, status='Pending'):
        return BloodRequest.objects.create(
            requester=need.requester, donor=donor, need=need, status=status,
        )

    def accepted(self, need, donor):
        blood_request = self.donor_request(need, donor)
        ok, _ = accept_donor_request(blood_request)
        self.assertTrue(ok)
        blood_request.refresh_from_db()
        return blood_request

    def login(self, role, account):
        self.client.logout()  # the app redirects already-logged-in users, so start clean
        response = self.client.post(reverse('login'), {
            'role': role, 'email': account.email, 'password': PASSWORD,
        })
        return response

    def eligible_ids(self, blood='O+'):
        return set(eligible_donors(blood).values_list('id', flat=True))

    def proof(self, name='proof.png', content=PNG, content_type='image/png'):
        return SimpleUploadedFile(name, content, content_type=content_type)

    def registration_payload(self, **overrides):
        data = {
            'email': 'newhospital@example.com',
            'phone': '0300 1234567',
            'hospital_name': 'City Care Hospital',
            'city': 'Lahore',
            'proof_type': 'employee_id',
            'proof_document': self.proof(),
            'password': PASSWORD,
            'confirm_password': PASSWORD,
        }
        data.update(overrides)
        return data


# =============================================================================
# 1-3. Requester registration, proof document, pending status
# =============================================================================
class RequesterRegistrationTests(BaseCase):
    def post(self, **overrides):
        return self.client.post(reverse('register_requester'), self.registration_payload(**overrides))

    def test_form_has_only_the_basic_registration_fields(self):
        self.assertEqual(
            list(RequesterForm().fields),
            ['requester_type', 'contact_name', 'email', 'phone', 'hospital_name',
             'city', 'proof_type', 'proof_document', 'password', 'confirm_password'],
        )

    def test_registration_page_does_not_ask_for_blood_group_or_request_details(self):
        html = self.client.get(reverse('register_requester')).content.decode()
        for field in ('required_blood_group', 'required_units', 'urgency',
                      'patient_name', 'date_and_time', 'hospital_address'):
            self.assertNotIn(f'name="{field}"', html)
        for field in ('email', 'phone', 'hospital_name', 'city', 'proof_type',
                      'proof_document', 'password', 'confirm_password'):
            self.assertIn(f'name="{field}"', html)

    def test_successful_registration_is_pending_and_creates_no_blood_request(self):
        response = self.post()
        self.assertRedirects(response, reverse('requester_verification_status'))
        requester = Requester.objects.get(email='newhospital@example.com')
        self.assertEqual(requester.verification_status, 'Pending')
        self.assertEqual(requester.proof_type, 'employee_id')
        self.assertTrue(requester.proof_document)
        self.assertNotEqual(requester.password, PASSWORD)  # hashed
        self.assertEqual(RequesterNeed.objects.count(), 0)
        self.assertEqual(BloodRequest.objects.count(), 0)

    def test_success_message_is_shown(self):
        response = self.post(follow=False)
        page = self.client.get(response.url)
        self.assertContains(page, 'waiting for admin verification')

    def test_client_cannot_self_approve_or_inject_blood_group(self):
        self.post(verification_status='Approved', required_blood_group='O+',
                  verified_by='1', is_approved='True')
        requester = Requester.objects.get(email='newhospital@example.com')
        self.assertEqual(requester.verification_status, 'Pending')
        self.assertEqual(requester.required_blood_group, '')
        self.assertIsNone(requester.verified_by)

    def test_stored_proof_filename_is_random_not_user_controlled(self):
        self.post()
        requester = Requester.objects.get(email='newhospital@example.com')
        self.assertTrue(requester.proof_document.name.startswith('requester_proofs/'))
        self.assertNotIn('proof.png', requester.proof_document.name)
        self.assertTrue(requester.proof_document.name.endswith('.png'))

    def test_proof_document_is_required(self):
        data = self.registration_payload()
        del data['proof_document']
        response = self.client.post(reverse('register_requester'), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Requester.objects.exists())
        self.assertIn('proof_document', response.context['form'].errors)

    def test_proof_type_is_required_and_must_be_valid(self):
        for value in ('', 'selfie'):
            response = self.post(proof_type=value, proof_document=self.proof())
            self.assertEqual(response.status_code, 200)
            self.assertIn('proof_type', response.context['form'].errors)
        self.assertFalse(Requester.objects.exists())

    def test_disallowed_file_type_is_rejected(self):
        response = self.post(proof_document=self.proof('virus.exe', b'MZ' + b'0' * 50, 'application/octet-stream'))
        self.assertIn('proof_document', response.context['form'].errors)
        self.assertFalse(Requester.objects.exists())

    def test_file_over_5mb_is_rejected(self):
        big = self.proof('big.png', PNG + b'0' * (5 * 1024 * 1024), 'image/png')
        response = self.post(proof_document=big)
        self.assertIn('proof_document', response.context['form'].errors)
        self.assertFalse(Requester.objects.exists())

    def test_empty_file_is_rejected(self):
        response = self.post(proof_document=self.proof('empty.png', b'', 'image/png'))
        self.assertIn('proof_document', response.context['form'].errors)

    def test_file_whose_content_does_not_match_its_extension_is_rejected(self):
        response = self.post(proof_document=self.proof('fake.png', b'<script>alert(1)</script>', 'image/png'))
        self.assertIn('proof_document', response.context['form'].errors)
        self.assertFalse(Requester.objects.exists())

    def test_valid_pdf_is_accepted(self):
        response = self.post(proof_document=self.proof('id.pdf', b'%PDF-1.4 test', 'application/pdf'))
        self.assertRedirects(response, reverse('requester_verification_status'))

    def test_phone_is_required_and_validated(self):
        for value in ('', 'abc', '123'):
            response = self.post(phone=value, proof_document=self.proof())
            self.assertIn('phone', response.context['form'].errors, value)
        self.assertFalse(Requester.objects.exists())

    def test_password_mismatch_and_duplicate_email(self):
        response = self.post(confirm_password='different1', proof_document=self.proof())
        self.assertIn('confirm_password', response.context['form'].errors)
        self.post()
        self.client.logout()
        response = self.post(proof_document=self.proof())
        self.assertIn('email', response.context['form'].errors)
        self.assertEqual(Requester.objects.count(), 1)

    def test_geocoding_uses_hospital_name_and_city(self):
        self.post()
        # Registration is instant; the location is looked up right afterwards.
        self.client.post(reverse('refresh_location'))
        query = self.geocode.call_args[0][0]
        self.assertIn('City Care Hospital', query)
        self.assertIn('Lahore', query)


# =============================================================================
# 3 + 8. Pending / rejected requesters are blocked ON THE BACKEND
# =============================================================================
class VerificationGateTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.donor_a = self.donor()
        self.approved = self.requester('Approved')

    def pending_login(self, status):
        requester = self.requester(status)
        self.login('requester', requester)
        return requester

    def test_pending_requester_login_goes_to_status_page(self):
        requester = self.requester('Pending')
        response = self.login('requester', requester)
        self.assertRedirects(response, reverse('requester_verification_status'))

    def test_rejected_login_shows_status_and_reason(self):
        requester = self.requester('Rejected', rejection_reason='Blurry document')
        self.login('requester', requester)
        self.assertContains(self.client.get(reverse('requester_verification_status')), 'Blurry document')

    def test_pending_cannot_create_blood_request_via_post(self):
        for status in ('Pending', 'Rejected'):
            requester = self.pending_login(status)
            response = self.client.post(
                reverse('new_request', args=[requester.id]),
                {'required_blood_group': 'O+', 'required_units': 1,
                 'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal'},
            )
            self.assertEqual(response.status_code, 403, status)
            self.assertContains(response, NOT_VERIFIED_MESSAGE, status_code=403)
            self.assertFalse(RequesterNeed.objects.filter(requester=requester).exists())
        self.assertEqual(BloodRequest.objects.count(), 0)

    def test_pending_page_views_redirect_to_status_with_message(self):
        requester = self.pending_login('Pending')
        for name, args in (
            ('new_request', [requester.id]),
            ('get_donors', [requester.id]),
            ('requester_requests', [requester.id]),
        ):
            response = self.client.get(reverse(name, args=args))
            self.assertRedirects(response, reverse('requester_verification_status'),
                                 fetch_redirect_response=False, msg_prefix=name)
        followed = self.client.get(reverse('requester_requests', args=[requester.id]), follow=True)
        self.assertContains(followed, NOT_VERIFIED_MESSAGE)

    def test_pending_cannot_contact_donor_or_cancel_anything(self):
        requester = self.pending_login('Pending')
        response = self.client.post(reverse('contact_donor', args=[self.donor_a.id, requester.id]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(BloodRequest.objects.count(), 0)

        need = self.need(self.approved)
        blood_request = self.donor_request(need, self.donor_a)
        self.assertEqual(self.client.post(reverse('cancel_blood_request', args=[blood_request.id])).status_code, 403)
        self.assertEqual(self.client.post(reverse('cancel_need', args=[requester.id, need.id])).status_code, 403)
        blood_request.refresh_from_db()
        self.assertEqual(blood_request.status, 'Pending')

    def test_requester_cannot_use_another_requesters_id(self):
        other = self.requester('Approved')
        self.login('requester', self.approved)
        response = self.client.post(reverse('new_request', args=[other.id]), {})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(RequesterNeed.objects.filter(requester=other).exists())

    def test_anonymous_cannot_create_blood_request(self):
        response = self.client.post(reverse('new_request', args=[self.approved.id]), {})
        self.assertRedirects(response, reverse('register_requester'), fetch_redirect_response=False)
        self.assertFalse(RequesterNeed.objects.exists())

    def test_model_level_guard_blocks_unapproved_requesters_everywhere(self):
        for status in ('Pending', 'Rejected'):
            requester = self.requester(status)
            with self.assertRaisesMessage(ValidationError, NOT_VERIFIED_MESSAGE):
                self.need(requester)
        self.assertFalse(RequesterNeed.objects.exists())

    def test_approved_requester_can_create_blood_request_with_blood_group(self):
        self.login('requester', self.approved)
        response = self.client.post(
            reverse('new_request', args=[self.approved.id]),
            {'required_blood_group': 'O+', 'required_units': 2,
             'date_and_time': '2030-01-01T10:00', 'urgency': 'Urgent', 'patient_name': 'Ali'},
        )
        need = RequesterNeed.objects.get(requester=self.approved)
        self.assertRedirects(response, reverse('get_donors_for_need', args=[self.approved.id, need.id]),
                             fetch_redirect_response=False)
        self.assertEqual(need.required_blood_group, 'O+')
        self.assertEqual(need.required_units, 2)

    def test_request_form_requires_blood_group(self):
        self.login('requester', self.approved)
        response = self.client.post(reverse('new_request', args=[self.approved.id]),
                                    {'required_units': 1, 'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('required_blood_group', response.context['form'].errors)
        self.assertFalse(RequesterNeed.objects.exists())


# =============================================================================
# 4-6. Admin verification
# =============================================================================
class AdminVerificationTests(BaseCase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.admin = User.objects.create_superuser('boss', 'boss@example.com', PASSWORD)
        self.admin_client = self.client_class()
        self.admin_client.force_login(self.admin)
        self.requester_obj = self.requester('Pending', proof_document='requester_proofs/x.png')

    def verify(self, action, **extra):
        return self.admin_client.post(
            reverse('admin:donor_requester_verify', args=[self.requester_obj.id]),
            {'verification_action': action, **extra},
        )

    def test_admin_list_shows_required_review_columns(self):
        response = self.admin_client.get(reverse('admin:DONOR_requester_changelist'))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        for text in (self.requester_obj.email, self.requester_obj.phone,
                     self.requester_obj.hospital_name, 'Lahore', 'Pending'):
            self.assertIn(text, html)

    def test_admin_detail_shows_proof_link_actions_and_dates(self):
        response = self.admin_client.get(reverse('admin:DONOR_requester_change', args=[self.requester_obj.id]))
        self.assertContains(response, reverse('admin_requester_proof', args=[self.requester_obj.id]))
        self.assertContains(response, 'Approve / Verify requester')
        self.assertContains(response, 'Reject requester')
        self.assertContains(response, 'Registered:')

    def test_status_cannot_be_edited_directly_only_through_actions(self):
        form_fields = self.admin_client.get(
            reverse('admin:DONOR_requester_change', args=[self.requester_obj.id])
        ).context['adminform'].form.fields
        self.assertNotIn('verification_status', form_fields)

    def test_approve_records_admin_and_time_and_unlocks_requests(self):
        self.verify('approve')
        r = Requester.objects.get(id=self.requester_obj.id)
        self.assertEqual(r.verification_status, 'Approved')
        self.assertEqual(r.verified_by, self.admin)
        self.assertIsNotNone(r.verified_at)
        self.assertIsNone(r.rejected_at)
        # ... and the requester can now create a blood request.
        self.login('requester', r)
        response = self.client.post(
            reverse('new_request', args=[r.id]),
            {'required_blood_group': 'A+', 'required_units': 1,
             'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(RequesterNeed.objects.filter(requester=r).count(), 1)

    def test_approval_sends_notification_email(self):
        self.verify('approve')
        self.assertEqual([m.to for m in mail.outbox], [[self.requester_obj.email]])

    def test_reject_requires_reason_in_existing_ui(self):
        self.verify('reject', rejection_reason='   ')
        self.assertEqual(Requester.objects.get(id=self.requester_obj.id).verification_status, 'Pending')

    def test_reject_records_admin_time_and_reason_and_keeps_requester_blocked(self):
        self.verify('reject', rejection_reason='Document unreadable')
        r = Requester.objects.get(id=self.requester_obj.id)
        self.assertEqual(r.verification_status, 'Rejected')
        self.assertEqual(r.rejected_by, self.admin)
        self.assertIsNotNone(r.rejected_at)
        self.assertEqual(r.rejection_reason, 'Document unreadable')
        self.assertIsNone(r.verified_by)
        self.login('requester', r)
        response = self.client.post(reverse('new_request', args=[r.id]),
                                    {'required_blood_group': 'A+', 'required_units': 1,
                                     'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(RequesterNeed.objects.exists())

    def test_rejecting_an_approved_requester_releases_donors_they_had_locked(self):
        approved = self.requester('Approved')
        donor = self.donor()
        need = self.need(approved)
        self.accepted(need, donor)
        self.assertNotIn(donor.id, self.eligible_ids())
        reject_requester(approved, self.admin, 'Fraud suspected')
        need.refresh_from_db()
        self.assertEqual(need.status, 'Cancelled')
        self.assertIn(donor.id, self.eligible_ids())

    def test_reapproving_a_rejected_requester_clears_rejection(self):
        reject_requester(self.requester_obj, self.admin, 'x')
        approve_requester(self.requester_obj, self.admin)
        r = Requester.objects.get(id=self.requester_obj.id)
        self.assertEqual((r.verification_status, r.rejected_by, r.rejection_reason), ('Approved', None, ''))

    def test_approving_dispatches_pre_existing_open_need(self):
        donor = self.donor()
        legacy = self.requester('Approved')
        need = self.need(legacy)
        Requester.objects.filter(id=legacy.id).update(verification_status='Pending')
        legacy.refresh_from_db()
        self.assertEqual(approve_requester(legacy, self.admin), 1)
        self.assertTrue(BloodRequest.objects.filter(need=need, donor=donor).exists())

    def test_only_staff_can_verify_or_download_proof(self):
        anonymous = self.client_class()
        response = anonymous.post(reverse('admin:donor_requester_verify', args=[self.requester_obj.id]),
                                  {'verification_action': 'approve'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Requester.objects.get(id=self.requester_obj.id).verification_status, 'Pending')
        self.assertEqual(anonymous.get(reverse('admin_requester_proof', args=[self.requester_obj.id])).status_code, 302)

        # a logged-in requester is not staff either
        self.login('requester', self.requester('Approved'))
        self.assertEqual(self.client.get(reverse('admin_requester_proof', args=[self.requester_obj.id])).status_code, 302)

    def test_staff_can_download_the_uploaded_proof(self):
        self.client.post(reverse('register_requester'), self.registration_payload())
        requester = Requester.objects.get(email='newhospital@example.com')
        response = self.admin_client.get(reverse('admin_requester_proof', args=[requester.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), PNG)

    def test_admin_cannot_create_blood_request_for_unapproved_requester(self):
        response = self.admin_client.post(reverse('admin:DONOR_requesterneed_add'), {
            'requester': self.requester_obj.id, 'required_blood_group': 'A+', 'required_units': 1,
            'date_and_time_0': '2030-01-01', 'date_and_time_1': '10:00:00', 'urgency': 'Normal',
            'status': 'Open', 'donor_requests-TOTAL_FORMS': 0, 'donor_requests-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 200)  # form re-rendered with an error
        self.assertContains(response, NOT_VERIFIED_MESSAGE)
        self.assertFalse(RequesterNeed.objects.exists())


# =============================================================================
# 9-13. Donor availability rules (A-D) enforced in the backend query
# =============================================================================
class DonorAvailabilityRuleTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.requester_obj = self.requester()
        self.need_obj = self.need(self.requester_obj)

    def test_a_accepted_request_makes_donor_unavailable_until_donation_or_cancellation(self):
        donor = self.donor()
        self.assertIn(donor.id, self.eligible_ids())
        self.accepted(self.need_obj, donor)
        self.assertNotIn(donor.id, self.eligible_ids())
        donor.refresh_from_db()
        self.assertIn('Accepted a request', donor.unavailability_reason())
        # accepting is NOT a donation: no cooldown / donation date recorded
        self.assertIsNone(donor.last_donation_date)
        self.assertIsNone(donor.unavailable_until)

    def test_pending_or_rejected_requests_do_not_lock_the_donor(self):
        pending, rejected = self.donor(), self.donor()
        self.donor_request(self.need_obj, pending, 'Pending')
        self.donor_request(self.need_obj, rejected, 'Rejected')
        self.assertTrue({pending.id, rejected.id} <= self.eligible_ids())

    def test_b_cooldown_blocks_donor_until_exactly_two_months_after_donation(self):
        donor = self.donor()
        blood_request = self.accepted(self.need_obj, donor)
        donated = date(2026, 10, 6)
        complete_donation(blood_request, donated) if donated <= today() else None
        if donated > today():  # clock earlier than the example date: use today
            donated = today()
            complete_donation(blood_request, donated)
        donor.refresh_from_db()
        next_available = add_months(donated)
        self.assertEqual(donor.unavailable_until, next_available)
        day_before = next_available - timedelta(days=1)
        self.assertNotIn(donor.id, set(eligible_donors('O+', today=day_before).values_list('id', flat=True)))
        self.assertIn(donor.id, set(eligible_donors('O+', today=next_available).values_list('id', flat=True)))

    def test_c_cancelled_by_donor_or_requester_or_whole_request_makes_donor_available(self):
        d1, d2, d3 = self.donor(), self.donor(), self.donor()
        r1 = self.accepted(self.need_obj, d1)
        n2 = self.need(self.requester_obj)
        r2 = self.accepted(n2, d2)
        n3 = self.need(self.requester_obj)
        self.accepted(n3, d3)
        for donor in (d1, d2, d3):
            self.assertNotIn(donor.id, self.eligible_ids())

        self.assertTrue(cancel_donor_request(r1, 'donor'))
        self.assertTrue(cancel_donor_request(r2, 'requester'))
        self.assertTrue(cancel_need(n3, 'requester'))

        self.assertTrue({d1.id, d2.id, d3.id} <= self.eligible_ids())
        for donor in (d1, d2, d3):
            donor.refresh_from_db()
            self.assertIsNone(donor.unavailable_until)      # no cooldown after a cancellation
            self.assertIsNone(donor.last_donation_date)
        r1.refresh_from_db()
        self.assertEqual((r1.status, r1.cancelled_by), ('Cancelled', 'donor'))
        self.assertIsNotNone(r1.cancelled_at)

    def test_d_expired_cooldown_makes_donor_eligible_even_if_flag_is_stale(self):
        # Flag still says "Temporarily unavailable" because nothing ran the clean-up.
        donor = self.donor(donor_availability='Temporarily unavailable',
                           last_donation_date=today() - timedelta(days=70),
                           unavailable_until=today() - timedelta(days=1))
        self.assertIn(donor.id, self.eligible_ids())
        self.assertIsNone(donor.unavailability_reason())

    def test_cooldown_still_running_blocks_even_if_flag_says_available(self):
        donor = self.donor(donor_availability='Available', unavailable_until=today() + timedelta(days=5))
        self.assertNotIn(donor.id, self.eligible_ids())

    def test_priority_cooldown_beats_a_cancelled_request(self):
        donor = self.donor(donor_availability='Temporarily unavailable',
                           unavailable_until=today() + timedelta(days=20))
        self.donor_request(self.need_obj, donor, 'Cancelled')
        self.assertNotIn(donor.id, self.eligible_ids())

    def test_priority_active_accepted_beats_expired_cooldown(self):
        donor = self.donor(unavailable_until=today() - timedelta(days=3))
        self.accepted(self.need_obj, donor)
        self.assertNotIn(donor.id, self.eligible_ids())

    def test_donor_switches_are_respected(self):
        off = self.donor(donor_availability='Not accepting requests')
        temp_no_date = self.donor(donor_availability='Temporarily unavailable')
        self.assertFalse({off.id, temp_no_date.id} & self.eligible_ids())

    def test_only_matching_blood_group(self):
        o = self.donor(blood='O+')
        a = self.donor(blood='A+')
        self.assertEqual(self.eligible_ids('O+') & {o.id, a.id}, {o.id})

    # ---- accept / cancel through the views ----
    def donor_client(self, donor):
        client = self.client_class()
        client.post(reverse('login'), {'role': 'donor', 'email': donor.email, 'password': PASSWORD})
        return client

    def test_donor_accepts_via_view_and_becomes_unavailable(self):
        donor = self.donor()
        blood_request = self.donor_request(self.need_obj, donor)
        client = self.donor_client(donor)
        client.post(reverse('donor_request_action', args=[blood_request.id, 'accept']))
        blood_request.refresh_from_db()
        self.assertEqual(blood_request.status, 'Accepted')
        self.assertIsNotNone(blood_request.accepted_at)
        self.assertNotIn(donor.id, self.eligible_ids())
        self.assertContains(client.get(reverse('donor_dashboard')), 'Cancel my acceptance')

    def test_donor_cannot_accept_second_request_while_one_is_active(self):
        donor = self.donor()
        first = self.donor_request(self.need_obj, donor)
        other_need = self.need(self.requester_obj, 'O+')
        second = self.donor_request(other_need, donor)
        client = self.donor_client(donor)
        client.post(reverse('donor_request_action', args=[first.id, 'accept']))
        response = client.post(reverse('donor_request_action', args=[second.id, 'accept']), follow=True)
        second.refresh_from_db()
        self.assertEqual(second.status, 'Pending')
        self.assertContains(response, 'already accepted another request')
        self.assertEqual(BloodRequest.objects.filter(donor=donor, status='Accepted').count(), 1)

    def test_accept_is_blocked_during_cooldown(self):
        donor = self.donor(donor_availability='Temporarily unavailable',
                           unavailable_until=today() + timedelta(days=10))
        blood_request = self.donor_request(self.need_obj, donor)
        ok, message = accept_donor_request(blood_request)
        self.assertFalse(ok)
        self.assertIn('rest period', message)
        blood_request.refresh_from_db()
        self.assertEqual(blood_request.status, 'Pending')

    def test_accept_twice_is_idempotent(self):
        donor = self.donor()
        blood_request = self.donor_request(self.need_obj, donor)
        self.assertTrue(accept_donor_request(blood_request)[0])
        self.assertFalse(accept_donor_request(blood_request)[0])

    def test_accept_on_cancelled_need_is_refused(self):
        donor = self.donor()
        blood_request = self.donor_request(self.need_obj, donor)
        RequesterNeed.objects.filter(id=self.need_obj.id).update(status='Cancelled')
        ok, message = accept_donor_request(blood_request)
        self.assertFalse(ok)
        self.assertIn('no longer active', message)

    def test_donor_can_only_act_on_their_own_requests(self):
        owner, intruder = self.donor(), self.donor()
        blood_request = self.donor_request(self.need_obj, owner)
        response = self.donor_client(intruder).post(
            reverse('donor_request_action', args=[blood_request.id, 'accept']))
        self.assertEqual(response.status_code, 404)

    def test_donor_cancel_via_view_frees_donor_and_reopens_request(self):
        donor = self.donor()
        blood_request = self.accepted(self.need_obj, donor)
        self.donor_client(donor).post(reverse('donor_request_action', args=[blood_request.id, 'cancel']))
        blood_request.refresh_from_db()
        self.assertEqual(blood_request.status, 'Cancelled')
        self.assertIn(donor.id, self.eligible_ids())
        self.need_obj.refresh_from_db()
        self.assertEqual(self.need_obj.status, 'Open')

    def test_unknown_donor_action_is_rejected(self):
        donor = self.donor()
        blood_request = self.donor_request(self.need_obj, donor)
        self.donor_client(donor).post(reverse('donor_request_action', args=[blood_request.id, 'explode']))
        blood_request.refresh_from_db()
        self.assertEqual(blood_request.status, 'Pending')


# =============================================================================
# 11-12. Donation completion & 2-month cooldown
# =============================================================================
class DonationCompletionTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.requester_obj = self.requester()
        self.need_obj = self.need(self.requester_obj)
        self.donor_obj = self.donor()
        self.blood_request = self.accepted(self.need_obj, self.donor_obj)

    def test_add_months_examples(self):
        self.assertEqual(add_months(date(2026, 10, 6)), date(2026, 12, 6))
        self.assertEqual(add_months(date(2026, 12, 31)), date(2027, 2, 28))
        self.assertEqual(add_months(date(2027, 12, 31)), date(2028, 2, 29))

    def test_completion_records_date_sets_cooldown_and_unavailable(self):
        donated = today() - timedelta(days=3)
        self.assertTrue(complete_donation(self.blood_request, donated))
        self.blood_request.refresh_from_db()
        self.donor_obj.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Completed')
        self.assertEqual(self.blood_request.donation_date, donated)
        self.assertIsNotNone(self.blood_request.completed_at)
        self.assertEqual(self.donor_obj.last_donation_date, donated)
        self.assertEqual(self.donor_obj.unavailable_until, add_months(donated))
        self.assertEqual(self.donor_obj.donor_availability, 'Temporarily unavailable')
        self.assertNotIn(self.donor_obj.id, self.eligible_ids())
        self.need_obj.refresh_from_db()
        self.assertEqual(self.need_obj.status, 'Fulfilled')
        self.assertIsNotNone(self.need_obj.completed_at)

    def test_only_an_accepted_request_can_be_completed(self):
        other = self.donor()
        pending = self.donor_request(self.need(self.requester_obj), other)
        self.assertFalse(complete_donation(pending))
        other.refresh_from_db()
        self.assertIsNone(other.last_donation_date)
        self.assertIn(other.id, self.eligible_ids())

    def test_future_donation_date_is_rejected_and_nothing_changes(self):
        with self.assertRaises(ValidationError):
            complete_donation(self.blood_request, today() + timedelta(days=1))
        self.blood_request.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Accepted')

    def test_completing_twice_does_not_extend_cooldown(self):
        complete_donation(self.blood_request, today())
        self.assertFalse(complete_donation(self.blood_request, today() - timedelta(days=30)))

    def test_old_donation_date_means_donor_is_available_right_away(self):
        donated = today() - timedelta(days=120)
        complete_donation(self.blood_request, donated)
        self.donor_obj.refresh_from_db()
        self.assertEqual(self.donor_obj.donor_availability, 'Available')
        self.assertIn(self.donor_obj.id, self.eligible_ids())

    def test_donor_waiting_requests_are_withdrawn_when_donation_completes(self):
        waiting = self.donor_request(self.need(self.requester_obj), self.donor_obj)
        complete_donation(self.blood_request, today())
        waiting.refresh_from_db()
        self.assertEqual((waiting.status, waiting.cancelled_by), ('Cancelled', 'system'))

    def test_donor_in_cooldown_receives_no_new_requests_then_does_after_expiry(self):
        complete_donation(self.blood_request, today())
        new_need = self.need(self.requester_obj)
        self.assertEqual(dispatch_need_to_matching_donors(new_need), 0)
        self.assertFalse(BloodRequest.objects.filter(need=new_need, donor=self.donor_obj).exists())

        # time passes: cooldown ends
        Doner.objects.filter(id=self.donor_obj.id).update(unavailable_until=today())
        later_need = self.need(self.requester_obj)
        self.assertEqual(dispatch_need_to_matching_donors(later_need), 1)
        self.assertTrue(BloodRequest.objects.filter(need=later_need, donor=self.donor_obj).exists())

    def test_expired_cooldown_flag_is_restored_when_donor_opens_dashboard(self):
        complete_donation(self.blood_request, today())
        Doner.objects.filter(id=self.donor_obj.id).update(unavailable_until=today())
        mail.outbox.clear()
        self.login('donor', self.donor_obj)
        self.client.get(reverse('donor_dashboard'))
        self.donor_obj.refresh_from_db()
        self.assertEqual(self.donor_obj.donor_availability, 'Available')
        self.assertIsNone(self.donor_obj.unavailable_until)
        self.assertEqual(len(mail.outbox), 1)  # "you can donate again" email

    def test_multi_unit_request_is_fulfilled_only_when_all_units_are_donated(self):
        need = self.need(self.requester_obj, units=2)
        d1, d2 = self.donor(), self.donor()
        r1, r2 = self.accepted(need, d1), self.accepted(need, d2)
        complete_donation(r1, today())
        need.refresh_from_db()
        self.assertEqual(need.status, 'Donor accepted')  # d2 still committed
        complete_donation(r2, today())
        need.refresh_from_db()
        self.assertEqual(need.status, 'Fulfilled')

    # ---- admin workflow ----
    def admin_client(self):
        admin = get_user_model().objects.create_superuser('root', 'root@example.com', PASSWORD)
        client = self.client_class()
        client.force_login(admin)
        return client

    def requester_client(self, requester=None):
        client = self.client_class()
        session = client.session
        session['requester_id'] = (requester or self.requester_obj).id
        session.save()
        return client

    def test_admin_can_no_longer_complete_a_donation(self):
        client = self.admin_client()
        page = client.get(reverse('admin:DONOR_bloodrequest_change', args=[self.blood_request.id]))
        self.assertNotContains(page, 'Mark donation completed')
        self.assertNotContains(page, 'name="donation_date"')
        client.post(reverse('admin:DONOR_bloodrequest_changelist'), {
            'action': 'mark_donation_completed', '_selected_action': [self.blood_request.id]})
        # status cannot be edited in the admin form either
        client.post(reverse('admin:DONOR_bloodrequest_change', args=[self.blood_request.id]),
                    {'donor': self.donor_obj.id, 'requester': self.requester_obj.id,
                     'need': self.need_obj.id, 'message': '', 'status': 'Completed'})
        self.blood_request.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Accepted')

    def test_requester_marks_donation_done_with_actual_date(self):
        donated = today() - timedelta(days=0)
        client = self.requester_client()
        page = client.get(reverse('requester_requests', args=[self.requester_obj.id]))
        self.assertContains(page, 'Donation done')
        mail.outbox.clear()
        client.post(reverse('complete_donation_by_requester', args=[self.blood_request.id]),
                    {'donation_date': donated.isoformat()})
        self.blood_request.refresh_from_db()
        self.donor_obj.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Completed')
        self.assertEqual(self.donor_obj.last_donation_date, donated)
        self.assertEqual(self.donor_obj.unavailable_until, add_months(donated))

    def test_donor_is_told_he_is_unavailable_for_two_months_and_until_when(self):
        client = self.requester_client()
        mail.outbox.clear()
        client.post(reverse('complete_donation_by_requester', args=[self.blood_request.id]), {})
        until = add_months(today())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.donor_obj.email])
        self.assertIn('unavailable', mail.outbox[0].body)
        self.assertIn('2 months', mail.outbox[0].body)
        self.assertIn(f'{until:%d %b %Y}', mail.outbox[0].body)
        donor_client = self.client_class()
        session = donor_client.session
        session['donor_id'] = self.donor_obj.id
        session.save()
        page = donor_client.get(reverse('donor_dashboard'))
        self.assertContains(page, 'unavailable for blood donation for 2 months')

    def test_requester_rejects_future_invalid_or_pre_acceptance_dates(self):
        client = self.requester_client()
        accepted_day = timezone.localtime(self.blood_request.accepted_at).date()
        for bad in ((today() + timedelta(days=2)).isoformat(), 'not-a-date',
                    (accepted_day - timedelta(days=5)).isoformat()):
            client.post(reverse('complete_donation_by_requester', args=[self.blood_request.id]),
                        {'donation_date': bad})
        self.blood_request.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Accepted')

    def test_only_the_owning_requester_can_complete_a_donation(self):
        other = self.requester()
        response = self.requester_client(other).post(
            reverse('complete_donation_by_requester', args=[self.blood_request.id]), {})
        self.assertEqual(response.status_code, 404)
        anonymous = self.client_class().post(
            reverse('complete_donation_by_requester', args=[self.blood_request.id]), {})
        self.assertEqual(anonymous.status_code, 302)
        self.blood_request.refresh_from_db()
        self.assertEqual(self.blood_request.status, 'Accepted')

    def test_staff_panel_has_no_donation_done_button(self):
        client = self.admin_client()
        page = client.get(reverse('staff_donor_requests') + '?status=Accepted')
        self.assertNotContains(page, 'Donation done')

    def test_admin_bulk_cancel_action_still_works(self):
        client = self.admin_client()
        client.post(reverse('admin:DONOR_bloodrequest_changelist'), {
            'action': 'cancel_without_donation', '_selected_action': [self.blood_request.id]})
        self.blood_request.refresh_from_db()
        self.assertEqual((self.blood_request.status, self.blood_request.cancelled_by), ('Cancelled', 'admin'))

    def test_requester_cancelling_accepted_request_emails_the_donor(self):
        mail.outbox.clear()
        self.requester_client().post(reverse('cancel_blood_request', args=[self.blood_request.id]))
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertEqual(mail.outbox[0].to, [self.donor_obj.email])
        self.assertIn('already been arranged', body)
        self.assertIn('Thank you for your acceptance', body)
        self.assertIn('You are available for blood donation', body)

    def test_donor_cancelling_or_admin_cancelling_sends_no_blood_arranged_email(self):
        mail.outbox.clear()
        cancel_donor_request(self.blood_request, 'donor')
        self.assertEqual(len(mail.outbox), 0)

    def test_admin_bulk_cancel_never_touches_completed_or_rejected(self):
        complete_donation(self.blood_request, today())
        rejected = self.donor_request(self.need(self.requester_obj), self.donor(), 'Rejected')
        client = self.admin_client()
        client.post(reverse('admin:DONOR_bloodrequest_changelist'), {
            'action': 'cancel_without_donation',
            '_selected_action': [self.blood_request.id, rejected.id]})
        self.blood_request.refresh_from_db()
        rejected.refresh_from_db()
        self.assertEqual((self.blood_request.status, rejected.status), ('Completed', 'Rejected'))

    def test_admin_donor_list_explains_availability(self):
        client = self.admin_client()
        response = client.get(reverse('admin:DONOR_doner_changelist'))
        self.assertContains(response, 'Accepted a request')


# =============================================================================
# 14-15. Automatic matching and what requesters can see
# =============================================================================
class AutomaticMatchingTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester()
        self.other_hospital = self.requester()

        self.a, self.b, self.c = self.donor('Donor A'), self.donor('Donor B'), self.donor('Donor C')
        # D: accepted another request, E: inside cooldown, F: cancelled earlier -> available
        self.d, self.e, self.f = self.donor('Donor D'), self.donor('Donor E'), self.donor('Donor F')
        self.accepted(self.need(self.other_hospital), self.d)
        done = self.accepted(self.need(self.other_hospital), self.e)
        complete_donation(done, today())
        cancelled = self.accepted(self.need(self.other_hospital), self.f)
        cancel_donor_request(cancelled, 'donor')
        self.wrong_group = self.donor('Donor AB', blood='AB-')
        mail.outbox.clear()

    def create_request_via_view(self, blood='O+'):
        self.login('requester', self.hospital)
        return self.client.post(
            reverse('new_request', args=[self.hospital.id]),
            {'required_blood_group': blood, 'required_units': 1,
             'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal'},
        )

    def test_request_is_automatically_sent_to_exactly_the_eligible_donors(self):
        self.create_request_via_view()
        need = RequesterNeed.objects.get(requester=self.hospital)
        got = set(BloodRequest.objects.filter(need=need).values_list('donor__name', flat=True))
        self.assertEqual(got, {'Donor A', 'Donor B', 'Donor C', 'Donor F'})
        for blocked in (self.d, self.e, self.wrong_group):
            self.assertFalse(BloodRequest.objects.filter(need=need, donor=blocked).exists())
        self.assertEqual(need.status, 'Donor contacted')

    def test_success_message_and_one_email_per_donor(self):
        response = self.create_request_via_view()
        self.assertContains(self.client.get(response.url), 'sent to 4 available O+ donors')
        self.assertEqual(len(mail.outbox), 4)
        recipients = {m.to[0] for m in mail.outbox}
        self.assertNotIn(self.d.email, recipients)
        self.assertNotIn(self.e.email, recipients)

    def test_no_duplicate_requests_when_dispatched_twice(self):
        self.create_request_via_view()
        need = RequesterNeed.objects.get(requester=self.hospital)
        self.assertEqual(dispatch_need_to_matching_donors(need), 0)
        self.assertEqual(BloodRequest.objects.filter(need=need).count(), 4)

    def test_contact_button_cannot_create_a_duplicate(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        url = reverse('contact_donor_for_need', args=[self.a.id, self.hospital.id, need.id])
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(BloodRequest.objects.filter(need=need, donor=self.a).count(), 1)

    def test_manual_contact_of_an_unavailable_donor_is_refused_by_backend(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        for blocked in (self.d, self.e):
            url = reverse('contact_donor_for_need', args=[blocked.id, self.hospital.id, need.id])
            self.assertEqual(self.client.get(url).status_code, 302)
            self.client.post(url)
        self.assertFalse(BloodRequest.objects.filter(need=need, donor__in=[self.d, self.e]).exists())

    def test_requester_only_sees_available_donors(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        response = self.client.get(reverse('get_donors_for_need', args=[self.hospital.id, need.id]))
        html = response.content.decode()
        for name in ('Donor A', 'Donor B', 'Donor C', 'Donor F'):
            self.assertIn(name, html)
        for name in ('Donor D', 'Donor E', 'Donor AB'):
            self.assertNotIn(name, html)
        self.assertEqual({d.name for d in response.context['donors']},
                         {'Donor A', 'Donor B', 'Donor C', 'Donor F'})

    def test_donor_disappears_from_list_the_moment_they_accept_and_returns_on_cancel(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        url = reverse('get_donors_for_need', args=[self.hospital.id, need.id])
        blood_request = self.accepted(need, self.a)
        self.assertNotIn('Donor A', {d.name for d in self.client.get(url).context['donors']})
        self.client.post(reverse('cancel_blood_request', args=[blood_request.id]))
        self.assertIn('Donor A', {d.name for d in self.client.get(url).context['donors']})

    def test_cancelled_blood_request_cannot_be_dispatched_or_contacted(self):
        need = self.need(self.hospital)
        cancel_need(need, 'requester')
        self.assertEqual(dispatch_need_to_matching_donors(need), 0)
        self.login('requester', self.hospital)
        self.client.post(reverse('contact_donor_for_need', args=[self.a.id, self.hospital.id, need.id]))
        self.assertFalse(BloodRequest.objects.filter(need=need).exists())

    def test_requester_cancel_whole_request_via_view(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        accepted = self.accepted(need, self.a)
        pending = self.donor_request(need, self.b)
        self.client.post(reverse('cancel_need', args=[self.hospital.id, need.id]))
        need.refresh_from_db()
        accepted.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual(need.status, 'Cancelled')
        self.assertIsNotNone(need.cancelled_at)
        self.assertEqual((accepted.status, pending.status), ('Cancelled', 'Cancelled'))
        self.assertIn(self.a.id, self.eligible_ids())

    def test_requester_cannot_cancel_another_requesters_request(self):
        self.login('requester', self.hospital)
        foreign = self.need(self.other_hospital)
        response = self.client.post(reverse('cancel_need', args=[self.hospital.id, foreign.id]))
        self.assertEqual(response.status_code, 404)
        foreign.refresh_from_db()
        self.assertNotEqual(foreign.status, 'Cancelled')

    def test_requester_cancel_accepted_request_does_not_start_cooldown(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        blood_request = self.accepted(need, self.a)
        self.client.post(reverse('cancel_blood_request', args=[blood_request.id]))
        self.a.refresh_from_db()
        self.assertIsNone(self.a.unavailable_until)
        self.assertIn(self.a.id, self.eligible_ids())

    def test_requester_dashboard_renders_with_cancel_button(self):
        self.login('requester', self.hospital)
        need = self.need(self.hospital)
        self.accepted(need, self.a)
        response = self.client.get(reverse('requester_requests', args=[self.hospital.id]))
        self.assertContains(response, 'Cancel blood request')
        self.assertContains(response, self.a.email)  # contact shown after acceptance

    def test_legacy_donor_request_without_a_need_still_renders(self):
        BloodRequest.objects.create(requester=self.hospital, donor=self.a, need=None)
        self.login('requester', self.hospital)
        self.assertEqual(self.client.get(reverse('requester_requests', args=[self.hospital.id])).status_code, 200)
        self.login('donor', self.a)
        self.assertEqual(self.client.get(reverse('donor_dashboard')).status_code, 200)


# =============================================================================
# 16. The existing map keeps working; only its donor query changed
# =============================================================================
class MapTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester()
        self.need_obj = self.need(self.hospital)
        self.login('requester', self.hospital)
        self.url = reverse('get_donors_for_need', args=[self.hospital.id, self.need_obj.id])

    def map_names(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response, {d['name'] for d in response.context['map_donors']}

    def test_map_markup_and_data_are_unchanged(self):
        available = self.donor('Map Donor')
        response, names = self.map_names()
        html = response.content.decode()
        self.assertIn('id="donorMap"', html)
        self.assertIn('leaflet', html)
        self.assertIn('id="map-donors-data"', html)
        marker = json.loads(json.dumps(response.context['map_donors'][0]))
        self.assertEqual(set(marker), {'name', 'blood_group', 'lat', 'lon', 'distance', 'score', 'location', 'rank'})
        self.assertEqual(names, {'Map Donor'})
        self.assertEqual(response.context['hospital_lat'], 31.52)

    def test_map_hides_accepted_and_cooldown_donors_and_shows_them_again_afterwards(self):
        free = self.donor('Free')
        locked = self.donor('Locked')
        resting = self.donor('Resting')
        accepted = self.accepted(self.need_obj, locked)
        done = self.accepted(self.need(self.hospital), resting)
        complete_donation(done, today())
        self.assertEqual(self.map_names()[1], {'Free'})

        cancel_donor_request(accepted, 'donor')                              # C: available again
        Doner.objects.filter(id=resting.id).update(unavailable_until=today())  # D: cooldown over
        self.assertEqual(self.map_names()[1], {'Free', 'Locked', 'Resting'})

    def test_hospital_location_falls_back_to_city_when_name_cannot_be_geocoded(self):
        no_coords = self.requester(latitude=None, longitude=None, hospital_name='Unknown Clinic')
        self.geocode.side_effect = [None, fake_location(31.1, 74.1)]
        self.assertEqual(ensure_requester_coordinates(no_coords), (31.1, 74.1))
        no_coords.refresh_from_db()
        self.assertEqual(no_coords.latitude, 31.1)

    def test_unlocatable_hospital_shows_error_instead_of_crashing(self):
        lost = self.requester(latitude=None, longitude=None)
        need = self.need(lost)
        self.geocode.return_value = None
        self.login('requester', lost)
        response = self.client.get(reverse('get_donors_for_need', args=[lost.id, need.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Hospital location could not be found')

    def test_get_donors_without_any_request_sends_requester_to_create_one(self):
        fresh = self.requester()
        self.login('requester', fresh)
        self.assertRedirects(self.client.get(reverse('get_donors', args=[fresh.id])),
                             reverse('new_request', args=[fresh.id]))


# =============================================================================
# Existing behaviour that must keep working + data migration
# =============================================================================
class RegressionTests(BaseCase):
    def test_donor_registration_and_login_still_work(self):
        response = self.client.post(reverse('register_donor'), {
            'name': 'New Donor', 'email': 'nd@example.com', 'phone': '03001234567',
            'city': 'Lahore', 'blood_grp': 'B+', 'gender': 'M', 'age': 30,
            'donor_availability': 'Available', 'approximate_location': 'Model Town, Lahore',
            'password': PASSWORD, 'confirm_password': PASSWORD,
        })
        self.assertRedirects(response, reverse('donor_dashboard'))
        self.client.post(reverse('logout'))
        donor = Doner.objects.get(email='nd@example.com')
        self.assertRedirects(self.login('donor', donor), reverse('donor_dashboard'))

    def test_wrong_password_is_rejected(self):
        donor = self.donor()
        response = self.client.post(reverse('login'), {'role': 'donor', 'email': donor.email, 'password': 'nope'})
        self.assertEqual(response.status_code, 200)

    def test_public_pages_render(self):
        for name in ('index', 'login', 'register_donor', 'register_requester'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_backfill_migration_moves_old_rejections_and_timestamps(self):
        import importlib
        from django.apps import apps
        migration = importlib.import_module('DONOR.migrations.0014_backfill_lifecycle_timestamps')
        admin = get_user_model().objects.create_superuser('old', 'old@example.com', PASSWORD)
        stamp = timezone.now() - timedelta(days=9)
        rejected = self.requester('Rejected', verified_by=admin, verified_at=stamp)
        hospital = self.requester()
        donor = self.donor(last_donation_date=today() - timedelta(days=5))
        need = self.need(hospital)
        completed = BloodRequest.objects.create(requester=hospital, donor=donor, need=need,
                                                status='Completed', responded_at=stamp)
        migration.backfill(apps, None)
        rejected.refresh_from_db()
        completed.refresh_from_db()
        self.assertEqual((rejected.rejected_by, rejected.rejected_at), (admin, stamp))
        self.assertIsNone(rejected.verified_by)
        self.assertEqual(completed.accepted_at, stamp)
        self.assertEqual(completed.completed_at, stamp)
        self.assertEqual(completed.donation_date, donor.last_donation_date)


# =============================================================================
# Every screen touched by this change still renders
# =============================================================================
class PageRenderTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester()
        self.need_obj = self.need(self.hospital, 'A+', units=2)
        self.a = self.donor('Renderable', blood='A+')
        admin = get_user_model().objects.create_superuser('r', 'r@example.com', PASSWORD)
        self.admin_client = self.client_class()
        self.admin_client.force_login(admin)

    def test_requester_pages(self):
        self.login('requester', self.hospital)
        self.assertContains(self.client.get(reverse('new_request', args=[self.hospital.id])), 'Create a blood request')
        contact = self.client.get(reverse('contact_donor_for_need', args=[self.a.id, self.hospital.id, self.need_obj.id]))
        self.assertContains(contact, 'A+ · 2 units')           # taken from the blood request, not registration
        self.assertContains(self.client.get(reverse('requester_requests', args=[self.hospital.id])), 'A+')

    def test_inactive_request_shows_message_not_donors(self):
        cancel_need(self.need_obj, 'requester')
        self.login('requester', self.hospital)
        response = self.client.get(reverse('get_donors_for_need', args=[self.hospital.id, self.need_obj.id]))
        self.assertContains(response, 'is cancelled')
        self.assertEqual(response.context['donors'], [])

    def test_donor_dashboard_states(self):
        blood_request = self.donor_request(self.need_obj, self.a)
        self.login('donor', self.a)
        page = self.client.get(reverse('donor_dashboard'))
        self.assertContains(page, 'A+')
        self.assertContains(page, 'Accept')
        accept_donor_request(blood_request)
        page = self.client.get(reverse('donor_dashboard'))
        self.assertContains(page, 'Cancel my acceptance')
        self.assertContains(page, 'Accepted a request')
        complete_donation(blood_request, today())
        page = self.client.get(reverse('donor_dashboard'))
        self.assertContains(page, 'Next available')
        self.assertContains(page, 'Donation recorded')

    def test_admin_screens(self):
        blood_request = self.donor_request(self.need_obj, self.a)
        for name, args in (
            ('admin:DONOR_requester_changelist', []),
            ('admin:DONOR_requester_change', [self.hospital.id]),
            ('admin:DONOR_requesterneed_changelist', []),
            ('admin:DONOR_requesterneed_add', []),
            ('admin:DONOR_requesterneed_change', [self.need_obj.id]),
            ('admin:DONOR_bloodrequest_changelist', []),
            ('admin:DONOR_bloodrequest_change', [blood_request.id]),
            ('admin:DONOR_doner_changelist', []),
            ('admin:DONOR_doner_change', [self.a.id]),
        ):
            self.assertEqual(self.admin_client.get(reverse(name, args=args)).status_code, 200, name)
        accept_donor_request(blood_request)
        complete_donation(blood_request, today())
        self.assertEqual(self.admin_client.get(reverse('admin:DONOR_bloodrequest_change', args=[blood_request.id])).status_code, 200)

    def test_admin_creating_request_for_approved_requester_auto_sends_it(self):
        response = self.admin_client.post(reverse('admin:DONOR_requesterneed_add'), {
            'requester': self.hospital.id, 'required_blood_group': 'A+', 'required_units': 1,
            'date_and_time_0': '2030-01-01', 'date_and_time_1': '10:00:00', 'urgency': 'Normal',
            'status': 'Open', 'donor_requests-TOTAL_FORMS': 0, 'donor_requests-INITIAL_FORMS': 0,
        })
        self.assertEqual(response.status_code, 302)
        new = RequesterNeed.objects.exclude(id=self.need_obj.id).get()
        self.assertTrue(BloodRequest.objects.filter(need=new, donor=self.a).exists())
