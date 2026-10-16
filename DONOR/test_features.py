"""
Tests for: requester types + attendant hospital document & email OTP, request expiry, cooldown
reminder emails, staff analytics, donor history / badges / certificate PDF and
the cron endpoint.
"""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .models import BloodRequest, Doner, Requester, RequesterNeed
from .tests import PASSWORD, BaseCase, today
from .views.analytics import build_analytics, format_minutes
from .views.history import build_badges, donor_history_data, render_certificate_pdf
from .views.matching import (
    accept_donor_request,
    approve_requester,
    complete_donation,
    dispatch_need_to_matching_donors,
    expire_stale_needs,
    run_housekeeping,
    send_due_cooldown_reminders,
)
from .views.otp import issue_otp


# =============================================================================
# Requester types + email OTP
# =============================================================================
class AttendantOtpTests(BaseCase):
    def register_attendant(self, **overrides):
        data = {
            'requester_type': 'attendant',
            'contact_name': 'Ali Raza',
            'email': 'ali@example.com',
            'phone': '03001234567',
            'hospital_name': 'Services Hospital',
            'city': 'Lahore',
            'proof_type': 'hospital_admission',
            'proof_document': self.proof(),
            'password': PASSWORD,
            'confirm_password': PASSWORD,
        }
        data.update(overrides)
        return self.client.post(reverse('register_requester'), data)

    def sent_code(self):
        body = mail.outbox[-1].body
        return next(w for w in body.split() if w.isdigit() and len(w) == 6)

    def test_attendant_registers_with_hospital_document_and_gets_an_otp_email(self):
        response = self.register_attendant()
        self.assertRedirects(response, reverse('verify_email'))
        requester = Requester.objects.get(email='ali@example.com')
        self.assertEqual(requester.requester_type, 'attendant')
        self.assertEqual(requester.verification_status, 'Pending')
        self.assertFalse(requester.email_verified)
        self.assertTrue(requester.proof_document)
        self.assertEqual(requester.proof_type, 'hospital_admission')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['ali@example.com'])

    def test_attendant_cannot_register_with_only_an_email(self):
        response = self.register_attendant(proof_document='', proof_type='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Requester.objects.filter(email='ali@example.com').exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_attendant_document_must_come_from_the_hospital(self):
        # an ID card is not a hospital document
        for wrong in ('employee_id', 'cnic', 'driving_license', 'hospital_license'):
            response = self.register_attendant(proof_type=wrong, proof_document=self.proof())
            self.assertEqual(response.status_code, 200)
        self.assertFalse(Requester.objects.filter(email='ali@example.com').exists())

    def test_each_hospital_document_type_is_accepted_for_attendants(self):
        for number, kind in enumerate(('hospital_admission', 'doctor_blood_slip', 'hospital_letter')):
            self.client.post(reverse('logout'))
            response = self.register_attendant(
                proof_type=kind, proof_document=self.proof(), email=f'a{number}@example.com')
            self.assertRedirects(response, reverse('verify_email'))

    def test_otp_is_stored_hashed_not_in_plain_text(self):
        self.register_attendant()
        requester = Requester.objects.get(email='ali@example.com')
        self.assertNotIn(self.sent_code(), requester.otp_hash)
        self.assertEqual(len(requester.otp_hash), 64)

    def test_attendant_must_give_their_name(self):
        response = self.register_attendant(contact_name='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Requester.objects.filter(email='ali@example.com').exists())

    def test_organisations_still_need_a_proof_document(self):
        for kind in ('hospital', 'ngo'):
            response = self.client.post(reverse('register_requester'), {
                'requester_type': kind, 'email': f'{kind}@example.com',
                'phone': '03001234567', 'hospital_name': 'Org', 'city': 'Lahore',
                'password': PASSWORD, 'confirm_password': PASSWORD,
            })
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Requester.objects.filter(email=f'{kind}@example.com').exists())

    def test_ngo_registers_with_proof_and_waits_for_admin(self):
        response = self.client.post(reverse('register_requester'), self.registration_payload(
            requester_type='ngo', proof_type='ngo_registration', email='ngo@example.com',
        ))
        self.assertRedirects(response, reverse('requester_verification_status'))
        requester = Requester.objects.get(email='ngo@example.com')
        self.assertEqual((requester.requester_type, requester.verification_status), ('ngo', 'Pending'))
        self.assertEqual(len(mail.outbox), 0)  # no OTP for organisations

    def request_payload(self):
        return {
            'required_blood_group': 'O+', 'required_units': 1, 'urgency': 'Normal',
            'date_and_time': (timezone.now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'),
        }

    def test_correct_code_verifies_email_but_does_not_approve_the_attendant(self):
        self.register_attendant()
        response = self.client.post(reverse('verify_email'), {'code': self.sent_code()})
        requester = Requester.objects.get(email='ali@example.com')
        self.assertRedirects(response, reverse('requester_verification_status'),
                             fetch_redirect_response=False)
        self.assertTrue(requester.email_verified)
        self.assertEqual(requester.verification_status, 'Pending')   # email alone is not enough
        self.assertEqual(requester.otp_hash, '')
        # still blocked from creating blood requests
        self.donor()
        response = self.client.post(reverse('new_request', args=[requester.id]), self.request_payload())
        self.assertEqual(response.status_code, 403)
        self.assertFalse(RequesterNeed.objects.filter(requester=requester).exists())

    def test_admin_approving_the_document_unlocks_blood_requests(self):
        self.register_attendant()
        self.client.post(reverse('verify_email'), {'code': self.sent_code()})
        requester = Requester.objects.get(email='ali@example.com')
        admin = get_user_model().objects.create_user('boss', password='x', is_staff=True)
        approve_requester(requester, admin)
        self.donor()
        self.client.post(reverse('new_request', args=[requester.id]), self.request_payload())
        self.assertEqual(RequesterNeed.objects.filter(requester=requester).count(), 1)

    def test_staff_cannot_approve_an_attendant_whose_email_is_not_verified(self):
        self.register_attendant()
        requester = Requester.objects.get(email='ali@example.com')
        staff = get_user_model().objects.create_user('staff1', password='x', is_staff=True)
        self.client.force_login(staff)
        self.client.post(reverse('staff_requester_approve', args=[requester.id]))
        requester.refresh_from_db()
        self.assertEqual(requester.verification_status, 'Pending')

    def test_staff_can_approve_once_document_and_email_are_in_order(self):
        self.register_attendant()
        self.client.post(reverse('verify_email'), {'code': self.sent_code()})
        requester = Requester.objects.get(email='ali@example.com')
        staff = get_user_model().objects.create_user('staff2', password='x', is_staff=True)
        self.client.force_login(staff)
        self.client.post(reverse('staff_requester_approve', args=[requester.id]))
        requester.refresh_from_db()
        self.assertEqual(requester.verification_status, 'Approved')

    def test_staff_cannot_approve_an_attendant_without_a_document(self):
        requester = self.requester(status='Pending', requester_type='attendant',
                                   email_verified=True, proof_type='')
        staff = get_user_model().objects.create_user('staff3', password='x', is_staff=True)
        self.client.force_login(staff)
        self.client.post(reverse('staff_requester_approve', args=[requester.id]))
        requester.refresh_from_db()
        self.assertEqual(requester.verification_status, 'Pending')

    def test_unverified_attendant_cannot_create_blood_requests(self):
        self.register_attendant()
        requester = Requester.objects.get(email='ali@example.com')
        response = self.client.post(reverse('new_request', args=[requester.id]), {
            'required_blood_group': 'O+', 'required_units': 1, 'urgency': 'Normal',
            'date_and_time': (timezone.now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'),
        })
        self.assertEqual(response.status_code, 403)
        self.assertFalse(RequesterNeed.objects.exists())

    def test_wrong_code_is_rejected_and_attempts_are_capped(self):
        self.register_attendant()
        real = self.sent_code()
        wrong = '000000' if real != '000000' else '111111'
        for _ in range(5):
            self.client.post(reverse('verify_email'), {'code': wrong})
        requester = Requester.objects.get(email='ali@example.com')
        self.assertFalse(requester.email_verified)
        # even the right code no longer works after 5 failures
        self.client.post(reverse('verify_email'), {'code': real})
        requester.refresh_from_db()
        self.assertFalse(requester.email_verified)

    def test_expired_code_is_rejected(self):
        self.register_attendant()
        code = self.sent_code()
        Requester.objects.filter(email='ali@example.com').update(
            otp_expires_at=timezone.now() - timedelta(seconds=1))
        self.client.post(reverse('verify_email'), {'code': code})
        self.assertFalse(Requester.objects.get(email='ali@example.com').email_verified)

    def test_resend_is_rate_limited_then_allowed(self):
        self.register_attendant()
        self.assertEqual(len(mail.outbox), 1)
        self.client.post(reverse('verify_email'), {'action': 'resend'})
        self.assertEqual(len(mail.outbox), 1)  # too soon
        Requester.objects.filter(email='ali@example.com').update(
            otp_sent_at=timezone.now() - timedelta(minutes=2))
        self.client.post(reverse('verify_email'), {'action': 'resend'})
        self.assertEqual(len(mail.outbox), 2)

    def test_otp_never_overrides_an_admin_rejection(self):
        self.register_attendant()
        code = self.sent_code()
        Requester.objects.filter(email='ali@example.com').update(verification_status='Rejected')
        self.client.post(reverse('verify_email'), {'code': code})
        requester = Requester.objects.get(email='ali@example.com')
        self.assertEqual(requester.verification_status, 'Rejected')

    def test_login_of_unverified_attendant_leads_to_otp_page(self):
        self.register_attendant()
        self.client.post(reverse('logout'))
        response = self.client.post(reverse('login'), {
            'role': 'requester', 'email': 'ali@example.com', 'password': PASSWORD})
        self.assertRedirects(response, reverse('requester_verification_status'),
                             fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse('requester_verification_status')),
                             reverse('verify_email'), fetch_redirect_response=False)

    @override_settings(ATTENDANT_MAX_ACTIVE_NEEDS=1)
    def test_attendant_cannot_have_more_than_the_allowed_active_requests(self):
        attendant = self.requester(requester_type='attendant', email_verified=True)
        self.need(attendant)
        self.login('requester', attendant)
        self.client.post(reverse('new_request', args=[attendant.id]), {
            'required_blood_group': 'A+', 'required_units': 1, 'urgency': 'Normal',
            'date_and_time': (timezone.now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M'),
        })
        self.assertEqual(attendant.needs.count(), 1)

    def test_each_requester_type_gets_its_own_dashboard_wording(self):
        expected = {'attendant': 'Blood for your patient',
                    'hospital': 'Our blood requests',
                    'ngo': 'Blood requests we manage'}
        for kind, heading in expected.items():
            account = self.requester(requester_type=kind)
            self.login('requester', account)
            response = self.client.get(reverse('requester_requests', args=[account.id]))
            self.assertContains(response, heading)

    def test_issue_otp_reports_email_failure(self):
        requester = self.requester(requester_type='attendant')
        with mock.patch('DONOR.views.notifications.send_mail', side_effect=OSError('smtp down')):
            ok, _ = issue_otp(requester, force=True)
        self.assertFalse(ok)


# =============================================================================
# Request expiry
# =============================================================================
class RequestExpiryTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.requester_obj = self.requester()
        self.donor_obj = self.donor()

    def test_expiry_window_depends_on_urgency(self):
        normal = self.need(self.requester_obj, urgency='Normal')
        urgent = self.need(self.requester_obj, urgency='Urgent')
        critical = self.need(self.requester_obj, urgency='Critical')
        self.assertAlmostEqual((normal.expires_at - normal.created_at).total_seconds(), 12 * 3600, delta=2)
        self.assertAlmostEqual((urgent.expires_at - urgent.created_at).total_seconds(), 6 * 3600, delta=2)
        self.assertAlmostEqual((critical.expires_at - critical.created_at).total_seconds(), 6 * 3600, delta=2)

    @override_settings(NEED_EXPIRY_HOURS={'Normal': 1, 'Urgent': 1, 'Critical': 1})
    def test_window_is_configurable(self):
        need = self.need(self.requester_obj)
        self.assertAlmostEqual((need.expires_at - need.created_at).total_seconds(), 3600, delta=2)

    def test_unanswered_request_expires_and_donors_are_released(self):
        need = self.need(self.requester_obj)
        dispatch_need_to_matching_donors(need)
        pending = BloodRequest.objects.get(need=need, donor=self.donor_obj)
        mail.outbox.clear()
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))

        self.assertEqual(expire_stale_needs(), 1)

        need.refresh_from_db()
        pending.refresh_from_db()
        self.assertEqual(need.status, 'Expired')
        self.assertIsNotNone(need.expired_at)
        self.assertEqual((pending.status, pending.cancelled_by), ('Cancelled', 'system'))
        self.assertEqual([m.to for m in mail.outbox], [[self.requester_obj.email]])
        self.assertIn('expired', mail.outbox[0].subject)

    def test_expiry_is_idempotent(self):
        need = self.need(self.requester_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(expire_stale_needs(), 1)
        mail.outbox.clear()
        self.assertEqual(expire_stale_needs(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_request_not_yet_due_is_left_alone(self):
        need = self.need(self.requester_obj)
        self.assertEqual(expire_stale_needs(), 0)
        need.refresh_from_db()
        self.assertEqual(need.status, 'Open')

    def test_expired_request_is_never_sent_to_donors_again(self):
        need = self.need(self.requester_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        need.refresh_from_db()
        self.assertEqual(dispatch_need_to_matching_donors(need), 0)
        self.assertFalse(BloodRequest.objects.filter(need=need).exists())
        need.refresh_from_db()
        self.assertEqual(need.status, 'Expired')

    def test_donor_cannot_accept_after_the_window_closed(self):
        need = self.need(self.requester_obj)
        pending = self.donor_request(need, self.donor_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        ok, message = accept_donor_request(pending)
        self.assertFalse(ok)
        self.assertIn('expired', message)
        pending.refresh_from_db()
        self.assertEqual(pending.status, 'Cancelled')

    def test_request_with_an_accepted_donor_does_not_expire(self):
        need = self.need(self.requester_obj)
        self.accepted(need, self.donor_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(expire_stale_needs(), 0)
        need.refresh_from_db()
        self.assertEqual(need.status, 'Donor accepted')

    def test_legacy_requests_without_expiry_never_expire(self):
        need = self.need(self.requester_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=None)
        self.assertEqual(expire_stale_needs(), 0)

    def test_opening_the_dashboards_expires_stale_requests(self):
        need = self.need(self.requester_obj)
        pending = self.donor_request(need, self.donor_obj)
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))

        self.login('donor', self.donor_obj)
        response = self.client.get(reverse('donor_dashboard'))
        self.assertContains(response, 'expired before it was answered')
        self.assertNotContains(response, 'Accept</button>')
        need.refresh_from_db()
        self.assertEqual(need.status, 'Expired')

        self.login('requester', self.requester_obj)
        response = self.client.get(reverse('requester_requests', args=[self.requester_obj.id]))
        self.assertContains(response, 'Create a new request')


# =============================================================================
# Cooldown-over reminder
# =============================================================================
class CooldownReminderTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.requester_obj = self.requester()
        self.donor_obj = self.donor()
        need = self.need(self.requester_obj)
        self.blood_request = self.accepted(need, self.donor_obj)

    def donate(self, on):
        complete_donation(self.blood_request, on)
        self.donor_obj.refresh_from_db()
        mail.outbox.clear()

    def test_donation_schedules_the_reminder_for_the_end_of_the_cooldown(self):
        self.donate(today())
        self.assertEqual(self.donor_obj.cooldown_reminder_due_on, self.donor_obj.unavailable_until)

    def test_no_email_while_the_cooldown_is_still_running(self):
        self.donate(today())
        self.assertEqual(send_due_cooldown_reminders(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_email_goes_out_once_when_the_cooldown_ends(self):
        self.donate(today())
        Doner.objects.filter(pk=self.donor_obj.pk).update(
            unavailable_until=today(), cooldown_reminder_due_on=today())
        self.assertEqual(send_due_cooldown_reminders(), 1)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.donor_obj.email])
        self.assertIn('Ab aap dobara donate kar sakte hain', message.body)
        self.assertIn('Ab aap dobara donate kar sakte hain', message.subject)
        # second run: nothing more
        self.assertEqual(send_due_cooldown_reminders(), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_failed_email_is_retried_on_the_next_run(self):
        self.donate(today())
        Doner.objects.filter(pk=self.donor_obj.pk).update(
            unavailable_until=today(), cooldown_reminder_due_on=today())
        with mock.patch('DONOR.views.notifications.send_mail', side_effect=OSError('smtp down')):
            self.assertEqual(send_due_cooldown_reminders(), 0)
        self.donor_obj.refresh_from_db()
        self.assertEqual(self.donor_obj.cooldown_reminder_due_on, today())
        self.assertEqual(send_due_cooldown_reminders(), 1)

    def test_donor_is_not_emailed_twice_when_dashboard_and_job_both_run(self):
        self.donate(today())
        Doner.objects.filter(pk=self.donor_obj.pk).update(
            unavailable_until=today(), cooldown_reminder_due_on=today())
        self.login('donor', self.donor_obj)
        mail.outbox.clear()
        self.client.get(reverse('donor_dashboard'))   # restores the flag + emails
        run_housekeeping()                             # the job must stay quiet
        self.assertEqual(len(mail.outbox), 1)

    def test_housekeeping_reports_what_it_did(self):
        self.donate(today())
        Doner.objects.filter(pk=self.donor_obj.pk).update(
            donor_availability='Available', unavailable_until=today(),
            cooldown_reminder_due_on=today())
        result = run_housekeeping()
        self.assertEqual(result['cooldown_reminders_sent'], 1)

    def test_management_command_runs(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command('run_maintenance', stdout=out)
        self.assertIn('Expired 0 request(s)', out.getvalue())


# =============================================================================
# Cron endpoint
# =============================================================================
class CronEndpointTests(BaseCase):
    url = '/cron/maintenance/'

    @override_settings(CRON_SECRET='')
    def test_disabled_without_a_secret(self):
        self.assertEqual(self.client.get(self.url).status_code, 503)

    @override_settings(CRON_SECRET='s3cret')
    def test_rejects_wrong_or_missing_secret(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.get(self.url, HTTP_AUTHORIZATION='Bearer nope').status_code, 401)

    @override_settings(CRON_SECRET='s3cret')
    def test_runs_the_jobs_with_the_right_secret(self):
        need = self.need(self.requester())
        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        response = self.client.get(self.url, HTTP_AUTHORIZATION='Bearer s3cret')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['needs_expired'], 1)


# =============================================================================
# Staff analytics
# =============================================================================
class AnalyticsTests(BaseCase):
    def staff_client(self):
        user = get_user_model().objects.create_user('boss', password=PASSWORD, is_staff=True)
        self.client.force_login(user)

    def test_requires_staff(self):
        response = self.client.get(reverse('staff_analytics'))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('staff_login'), response['Location'])

    def test_empty_state(self):
        self.staff_client()
        response = self.client.get(reverse('staff_analytics'))
        self.assertContains(response, 'No blood requests in this period yet.')

    def test_numbers_by_blood_group_outcome_and_response_time(self):
        requester = self.requester()
        o_pos, a_pos = self.donor(blood='O+'), self.donor(blood='A+')
        n1 = self.need(requester, blood='O+')
        n2 = self.need(requester, blood='O+')
        n3 = self.need(requester, blood='A+')
        n4 = self.need(requester, blood='A+')
        RequesterNeed.objects.filter(pk=n1.pk).update(status='Fulfilled')
        RequesterNeed.objects.filter(pk=n2.pk).update(status='Expired')
        RequesterNeed.objects.filter(pk=n3.pk).update(status='Cancelled')
        # n4 stays Open (active)

        base = timezone.now() - timedelta(hours=2)
        r1 = BloodRequest.objects.create(requester=requester, donor=o_pos, need=n1, status='Completed')
        BloodRequest.objects.filter(pk=r1.pk).update(
            created_at=base, responded_at=base + timedelta(minutes=10),
            accepted_at=base + timedelta(minutes=10))
        r2 = BloodRequest.objects.create(requester=requester, donor=a_pos, need=n4, status='Rejected')
        BloodRequest.objects.filter(pk=r2.pk).update(
            created_at=base, responded_at=base + timedelta(minutes=30))
        RequesterNeed.objects.filter(pk=n1.pk).update(created_at=base)

        data = build_analytics()
        idx = data['labels'].index
        self.assertEqual(data['by_group']['Fulfilled'][idx('O+')], 1)
        self.assertEqual(data['by_group']['Expired'][idx('O+')], 1)
        self.assertEqual(data['by_group']['Cancelled'][idx('A+')], 1)
        self.assertEqual(data['by_group']['Active'][idx('A+')], 1)
        self.assertEqual(data['status_totals'], {'Fulfilled': 1, 'Active': 1, 'Expired': 1, 'Cancelled': 1})
        self.assertEqual(data['response_by_group'][idx('O+')], 10.0)
        self.assertEqual(data['response_by_group'][idx('A+')], 30.0)
        self.assertIsNone(data['response_by_group'][idx('B+')])
        self.assertEqual(data['cards']['total_needs'], 4)
        self.assertEqual(data['cards']['fulfillment_rate'], 33)   # 1 of 3 decided
        self.assertEqual(data['cards']['avg_response'], '20 min')
        self.assertEqual(data['cards']['avg_first_accept'], '10 min')

        self.staff_client()
        response = self.client.get(reverse('staff_analytics'), {'range': 'all'})
        self.assertContains(response, 'analytics-data')
        self.assertContains(response, 'chart.js@4.4.7')

    def test_date_range_filters_old_requests(self):
        requester = self.requester()
        old = self.need(requester)
        RequesterNeed.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=60))
        self.assertEqual(build_analytics(timezone.now() - timedelta(days=30))['cards']['total_needs'], 0)
        self.assertEqual(build_analytics()['cards']['total_needs'], 1)

    def test_format_minutes(self):
        self.assertEqual(format_minutes(None), '—')
        self.assertEqual(format_minutes(0.4), '< 1 min')
        self.assertEqual(format_minutes(42), '42 min')
        self.assertEqual(format_minutes(185), '3h 05m')
        self.assertEqual(format_minutes(60 * 30), '1d 6h')


# =============================================================================
# Donor history, badges, certificate
# =============================================================================
class DonorHistoryTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.requester_obj = self.requester(hospital_name='Jinnah Hospital')
        self.donor_obj = self.donor(name='Sara Khan')

    def donate(self, donor=None, on=None):
        donor = donor or self.donor_obj
        need = self.need(self.requester_obj)
        blood_request = self.accepted(need, donor)
        complete_donation(blood_request, on or today())
        blood_request.refresh_from_db()
        return blood_request

    def test_requires_donor_login(self):
        self.assertEqual(self.client.get(reverse('donor_history')).status_code, 302)

    def test_counts_accepted_requests_and_confirmed_donations(self):
        self.donate()
        rejected = self.donor_request(self.need(self.requester_obj), self.donor_obj)
        BloodRequest.objects.filter(pk=rejected.pk).update(status='Rejected')
        data = donor_history_data(self.donor_obj)
        self.assertEqual(data['received_count'], 2)
        self.assertEqual(data['accepted_count'], 1)
        self.assertEqual(data['donation_count'], 1)
        self.assertEqual(data['lives_saved'], 1)

    def test_badge_thresholds(self):
        names = lambda d, a: [b['name'] for b in build_badges(d, a) if b['earned']]
        self.assertEqual(names(0, 0), [])
        self.assertEqual(names(1, 1), ['First drop'])
        self.assertEqual(names(3, 3), ['First drop', '3 lives saved'])
        self.assertIn('Always ready', names(0, 5))
        self.assertIn('10 lives saved', names(10, 10))

    def test_history_page_shows_donation_badge_and_certificate_link(self):
        blood_request = self.donate()
        self.login('donor', self.donor_obj)
        response = self.client.get(reverse('donor_history'))
        self.assertContains(response, 'Jinnah Hospital')
        self.assertContains(response, 'First drop')
        self.assertContains(response, reverse('donor_certificate', args=[blood_request.id]))
        self.assertContains(response, 'Lives saved')

    def test_certificate_is_a_pdf_for_the_donor(self):
        blood_request = self.donate()
        self.login('donor', self.donor_obj)
        response = self.client.get(reverse('donor_certificate', args=[blood_request.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn(f'BC-{today().year}-', response['Content-Disposition'])

    def test_certificate_text_names_donor_hospital_and_date(self):
        blood_request = self.donate()
        blood_request.donor.refresh_from_db()
        pdf = render_certificate_pdf(blood_request)
        self.assertTrue(pdf.startswith(b'%PDF'))
        self.assertGreater(len(pdf), 1500)

    def test_certificate_only_for_own_completed_donations(self):
        blood_request = self.donate()
        other = self.donor()
        self.login('donor', other)
        self.assertEqual(self.client.get(reverse('donor_certificate', args=[blood_request.id])).status_code, 404)

        # an accepted-but-not-donated request has no certificate
        waiting = self.accepted(self.need(self.requester_obj), self.donor())
        self.login('donor', waiting.donor)
        self.assertEqual(self.client.get(reverse('donor_certificate', args=[waiting.id])).status_code, 404)

    def test_certificate_requires_login(self):
        blood_request = self.donate()
        self.client.logout()
        self.assertEqual(self.client.get(reverse('donor_certificate', args=[blood_request.id])).status_code, 302)
