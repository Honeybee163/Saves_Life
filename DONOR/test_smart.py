"""
Tests for the "Smart" part: Haversine distance, donor ranking score, urgency
levels (Critical / Urgent / Normal) with wave-based alerts, and the 5/10/20 km
radius filter on the donor map.
"""
import importlib
from datetime import date, timedelta

from django.apps import apps
from django.core import mail
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .form import RequesterNeedForm
from .models import BloodRequest, Requester, RequesterNeed
from .ranking import (
    donor_history_counts,
    haversine_km,
    rank_donors,
    score_donor,
)
from .tests import BaseCase
from .views.matching import (
    accept_donor_request,
    dispatch_need_to_matching_donors,
    escalate_need,
    run_housekeeping,
)

HOSPITAL = (31.52, 74.35)

WAVES = {
    'Critical': {'first_wave': 25, 'next_wave': 25, 'interval_minutes': 10},
    'Urgent': {'first_wave': 10, 'next_wave': 10, 'interval_minutes': 30},
    'Normal': {'first_wave': 5, 'next_wave': 5, 'interval_minutes': 120},
}

TODAY = date(2026, 10, 10)


# =============================================================================
# Pure maths - no database
# =============================================================================
class HaversineTests(SimpleTestCase):
    def test_same_point_is_zero(self):
        self.assertEqual(haversine_km(31.52, 74.35, 31.52, 74.35), 0)

    def test_is_symmetric(self):
        a = haversine_km(31.52, 74.35, 33.68, 73.05)
        b = haversine_km(33.68, 73.05, 31.52, 74.35)
        self.assertAlmostEqual(a, b, places=9)

    def test_one_degree_of_latitude_is_about_111_km(self):
        self.assertAlmostEqual(haversine_km(31.0, 74.0, 32.0, 74.0), 111.2, delta=0.3)

    def test_lahore_to_islamabad_is_about_270_km(self):
        self.assertAlmostEqual(haversine_km(31.5204, 74.3587, 33.6844, 73.0479), 270, delta=5)


class ScoreTests(SimpleTestCase):
    def score(self, distance=5, last=None, accepted=0, responded=0, completed=0):
        return score_donor(distance, last, accepted, responded, completed, TODAY)

    def test_closer_donor_scores_higher(self):
        self.assertGreater(self.score(2)[0], self.score(12)[0])
        self.assertGreater(self.score(12)[0], self.score(24)[0])

    def test_distance_beyond_25_km_adds_nothing(self):
        self.assertEqual(self.score(25)[1]['distance'], 0)
        self.assertEqual(self.score(80)[1]['distance'], 0)

    def test_unknown_distance_is_ranked_last_for_distance(self):
        self.assertEqual(self.score(None)[1]['distance'], 0)

    def test_longer_rest_scores_higher_up_to_six_months(self):
        short = self.score(last=TODAY - timedelta(days=61))[1]['rest']
        long = self.score(last=TODAY - timedelta(days=150))[1]['rest']
        capped = self.score(last=TODAY - timedelta(days=700))[1]['rest']
        self.assertLess(short, long)
        self.assertEqual(capped, 25)

    def test_never_donated_is_neutral_not_best(self):
        never = self.score(last=None)[1]['rest']
        self.assertGreater(never, self.score(last=TODAY - timedelta(days=61))[1]['rest'])
        self.assertLess(never, 25)

    def test_saying_yes_before_beats_saying_no_before(self):
        yes = self.score(accepted=4, responded=4)[0]
        new = self.score(accepted=0, responded=0)[0]
        no = self.score(accepted=0, responded=4)[0]
        self.assertGreater(yes, new)
        self.assertGreater(new, no)

    def test_completed_donations_add_experience_up_to_five(self):
        none = self.score(completed=0)[1]['experience']
        some = self.score(completed=2)[1]['experience']
        many = self.score(completed=5)[1]['experience']
        self.assertLess(none, some)
        self.assertEqual(many, 15)
        self.assertEqual(self.score(completed=40)[1]['experience'], 15)

    def test_total_is_between_0_and_100_and_equals_the_parts(self):
        total, parts = self.score(0, TODAY - timedelta(days=400), 50, 50, 50)
        self.assertLessEqual(total, 100)
        self.assertAlmostEqual(total, sum(parts.values()), delta=0.2)
        low, _ = self.score(None, TODAY - timedelta(days=60), 0, 20, 0)
        self.assertGreaterEqual(low, 0)


# =============================================================================
# Ranking against the database
# =============================================================================
class RankingTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester(latitude=HOSPITAL[0], longitude=HOSPITAL[1])

    def at(self, km_north, **extra):
        """A donor roughly `km_north` km north of the hospital."""
        return self.donor(latitude=HOSPITAL[0] + km_north / 111.2, longitude=HOSPITAL[1], **extra)

    def history(self, donor, status, count=1, **fields):
        for _ in range(count):
            BloodRequest.objects.create(
                requester=self.hospital, donor=donor, need=self.need(self.hospital),
                status=status, **fields,
            )

    def test_nearer_donor_ranks_first_when_everything_else_is_equal(self):
        far, near, mid = self.at(15), self.at(1), self.at(7)
        ranked = rank_donors([far, near, mid], *HOSPITAL, today=TODAY)
        self.assertEqual([r['donor'] for r in ranked], [near, mid, far])
        self.assertEqual([r['rank'] for r in ranked], [1, 2, 3])

    def test_distance_is_haversine_and_rounded(self):
        donor = self.at(10)
        item = rank_donors([donor], *HOSPITAL)[0]
        self.assertAlmostEqual(item['distance'], haversine_km(*HOSPITAL, donor.latitude, donor.longitude), delta=0.006)

    def test_longer_rested_donor_beats_recently_donated_one(self):
        fresh = self.at(3, last_donation_date=TODAY - timedelta(days=62))
        rested = self.at(3, last_donation_date=TODAY - timedelta(days=170))
        ranked = rank_donors([fresh, rested], *HOSPITAL, today=TODAY)
        self.assertEqual(ranked[0]['donor'], rested)

    def test_donor_who_said_yes_before_beats_a_new_donor_who_beats_a_refuser(self):
        helper, newcomer, refuser = self.at(3), self.at(3), self.at(3)
        now = timezone.now()
        self.history(helper, 'Completed', 3, accepted_at=now, completed_at=now, donation_date=TODAY)
        self.history(refuser, 'Rejected', 3)
        ranked = rank_donors([refuser, newcomer, helper], *HOSPITAL, today=TODAY)
        self.assertEqual([r['donor'] for r in ranked], [helper, newcomer, refuser])

    def test_history_counts_ignore_requests_the_donor_never_answered(self):
        donor = self.at(3)
        now = timezone.now()
        self.history(donor, 'Accepted', 1, accepted_at=now)
        self.history(donor, 'Completed', 1, accepted_at=now, completed_at=now)
        self.history(donor, 'Rejected', 1)
        self.history(donor, 'Cancelled', 1, cancelled_by='donor')
        self.history(donor, 'Cancelled', 2, cancelled_by='system')       # never asked the donor
        self.history(donor, 'Cancelled', 1, cancelled_by='requester')    # withdrawn before an answer
        self.history(donor, 'Pending', 1)
        accepted, responded, completed = donor_history_counts([donor.id])[donor.id]
        self.assertEqual((accepted, responded, completed), (2, 4, 1))

    def test_donor_without_history_has_no_row_and_defaults_to_zero(self):
        donor = self.at(3)
        self.assertNotIn(donor.id, donor_history_counts([donor.id]))
        item = rank_donors([donor], *HOSPITAL)[0]
        self.assertEqual((item['accepted'], item['completed']), (0, 0))

    def test_breakdown_is_returned_for_each_donor(self):
        item = rank_donors([self.at(2)], *HOSPITAL, today=TODAY)[0]
        self.assertEqual(set(item['breakdown']), {'distance', 'rest', 'response', 'experience'})

    def test_radius_keeps_only_donors_inside_it(self):
        near, mid, far = self.at(3), self.at(8), self.at(18)
        for radius, expected in ((5, [near]), (10, [near, mid]), (20, [near, mid, far])):
            ranked = rank_donors([near, mid, far], *HOSPITAL, radius_km=radius)
            self.assertEqual([r['donor'] for r in ranked], expected, radius)

    def test_donor_without_coordinates_is_ranked_last_but_not_dropped(self):
        lost = self.donor(latitude=None, longitude=None)
        near = self.at(2)
        ranked = rank_donors([lost, near], *HOSPITAL)
        self.assertEqual([r['donor'] for r in ranked], [near, lost])
        self.assertIsNone(ranked[1]['distance'])
        # ...but a radius cannot vouch for an unknown distance
        self.assertEqual([r['donor'] for r in rank_donors([lost, near], *HOSPITAL, radius_km=20)], [near])

    def test_unknown_hospital_location_still_ranks_without_crashing(self):
        ranked = rank_donors([self.at(1), self.at(2)], None, None)
        self.assertEqual(len(ranked), 2)
        self.assertTrue(all(r['distance'] is None for r in ranked))


# =============================================================================
# Urgency: Critical / Urgent / Normal and waves of alerts
# =============================================================================
@override_settings(DISPATCH_WAVES=WAVES)
class UrgencyDispatchTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester(latitude=HOSPITAL[0], longitude=HOSPITAL[1])
        # 8 O+ donors, 2 km, 4 km ... 16 km from the hospital
        self.donors = [
            self.donor(f'D{km}', latitude=HOSPITAL[0] + km / 111.2, longitude=HOSPITAL[1])
            for km in range(2, 18, 2)
        ]
        mail.outbox.clear()

    def alerted(self, need):
        return set(BloodRequest.objects.filter(need=need).values_list('donor__name', flat=True))

    def test_urgency_choices_are_normal_urgent_critical(self):
        self.assertEqual(
            [value for value, _ in RequesterNeed._meta.get_field('urgency').choices],
            ['Normal', 'Urgent', 'Critical'],
        )

    def test_form_accepts_critical_and_rejects_the_old_emergency_name(self):
        data = {
            'required_blood_group': 'O+', 'required_units': 1,
            'date_and_time': '2030-01-01T10:00', 'urgency': 'Critical',
        }
        self.assertTrue(RequesterNeedForm(data).is_valid())
        self.assertFalse(RequesterNeedForm({**data, 'urgency': 'Emergency'}).is_valid())

    def test_critical_alerts_more_donors_than_urgent_and_normal(self):
        counts = {}
        for urgency in ('Normal', 'Urgent', 'Critical'):
            need = self.need(self.hospital, urgency=urgency)
            counts[urgency] = dispatch_need_to_matching_donors(need)
        self.assertEqual(counts['Normal'], 5)
        self.assertEqual(counts['Urgent'], 8)    # first wave of 10, only 8 exist
        self.assertEqual(counts['Critical'], 8)
        self.assertLess(counts['Normal'], counts['Critical'])

    @override_settings(DISPATCH_WAVES={
        **WAVES, 'Critical': {'first_wave': 6, 'next_wave': 6, 'interval_minutes': 10},
        'Urgent': {'first_wave': 3, 'next_wave': 3, 'interval_minutes': 30},
    })
    def test_first_wave_size_follows_urgency(self):
        sizes = [
            dispatch_need_to_matching_donors(self.need(self.hospital, urgency=u))
            for u in ('Normal', 'Urgent', 'Critical')
        ]
        self.assertEqual(sizes, [5, 3, 6])

    def test_first_wave_goes_to_the_best_ranked_donors(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        self.assertEqual(self.alerted(need), {'D2', 'D4', 'D6', 'D8', 'D10'})  # the 5 nearest
        self.assertEqual(len(mail.outbox), 5)

    def test_critical_email_is_flagged(self):
        need = self.need(self.hospital, urgency='Critical')
        dispatch_need_to_matching_donors(need)
        self.assertTrue(all(m.subject.startswith('[CRITICAL]') for m in mail.outbox))
        self.assertIn('CRITICAL REQUEST', mail.outbox[0].body)

    def test_normal_email_is_not_flagged(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        self.assertFalse(any('CRITICAL' in m.subject for m in mail.outbox))

    # ---- escalation -------------------------------------------------------
    def backdate(self, need, minutes):
        BloodRequest.objects.filter(need=need).update(
            created_at=timezone.now() - timedelta(minutes=minutes))

    def test_nothing_more_is_sent_before_the_interval_passes(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        self.backdate(need, 60)                       # interval is 120 min
        self.assertEqual(escalate_need(need), 0)
        self.assertEqual(len(self.alerted(need)), 5)

    def test_next_best_donors_are_alerted_after_the_interval(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        mail.outbox.clear()
        self.backdate(need, 121)
        self.assertEqual(escalate_need(need), 3)      # only 3 donors were left
        self.assertEqual(self.alerted(need), {d.name for d in self.donors})
        self.assertEqual(len(mail.outbox), 3)
        self.assertEqual(escalate_need(need), 0)      # nobody left to alert

    @override_settings(DISPATCH_WAVES={
        'Critical': {'first_wave': 3, 'next_wave': 3, 'interval_minutes': 10},
        'Urgent': {'first_wave': 3, 'next_wave': 3, 'interval_minutes': 30},
        'Normal': {'first_wave': 3, 'next_wave': 3, 'interval_minutes': 120},
    })
    def test_critical_widens_the_circle_faster_than_urgent_and_normal(self):
        needs = {u: self.need(self.hospital, urgency=u) for u in ('Critical', 'Urgent', 'Normal')}
        for need in needs.values():
            dispatch_need_to_matching_donors(need)
            self.backdate(need, 11)                   # 11 minutes later...
        self.assertEqual(escalate_need(needs['Critical']), 3)   # interval 10 min: next wave
        self.assertEqual(escalate_need(needs['Urgent']), 0)     # interval 30 min: wait
        self.assertEqual(escalate_need(needs['Normal']), 0)     # interval 120 min: wait

    @override_settings(DISPATCH_WAVES={**WAVES, 'Critical': {'first_wave': 3, 'next_wave': 3, 'interval_minutes': 10}})
    def test_critical_escalates_after_ten_minutes(self):
        need = self.need(self.hospital, urgency='Critical')
        dispatch_need_to_matching_donors(need)
        self.assertEqual(len(self.alerted(need)), 3)
        self.backdate(need, 11)
        self.assertEqual(escalate_need(need), 3)
        self.assertEqual(len(self.alerted(need)), 6)

    def test_no_escalation_once_a_donor_has_accepted(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        first = BloodRequest.objects.filter(need=need).order_by('id').first()
        ok, _ = accept_donor_request(first)
        self.assertTrue(ok)
        self.backdate(need, 500)
        self.assertEqual(escalate_need(need), 0)

    def test_no_escalation_for_cancelled_expired_or_unapproved_requests(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        self.backdate(need, 500)

        RequesterNeed.objects.filter(pk=need.pk).update(status='Cancelled')
        need.refresh_from_db()
        self.assertEqual(escalate_need(need), 0)

        RequesterNeed.objects.filter(pk=need.pk).update(
            status='Open', expires_at=timezone.now() - timedelta(minutes=1))
        need.refresh_from_db()
        self.assertEqual(escalate_need(need), 0)

        RequesterNeed.objects.filter(pk=need.pk).update(expires_at=timezone.now() + timedelta(hours=5))
        Requester.objects.filter(pk=self.hospital.pk).update(verification_status='Rejected')
        need = RequesterNeed.objects.select_related('requester').get(pk=need.pk)
        self.assertEqual(escalate_need(need), 0)

    def test_donor_who_rejected_is_not_asked_again_on_escalation(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        BloodRequest.objects.filter(need=need).update(status='Rejected')
        self.backdate(need, 500)
        escalate_need(need)
        for donor in self.donors:
            self.assertEqual(BloodRequest.objects.filter(need=need, donor=donor).count(), 1)

    def test_a_donor_who_registers_later_is_found_after_the_interval(self):
        need = self.need(self.hospital, urgency='Normal')
        for donor in self.donors:      # nobody matches when the request is made
            donor.delete()
        self.assertEqual(dispatch_need_to_matching_donors(need), 0)
        late = self.donor('Late', latitude=HOSPITAL[0] + 0.01, longitude=HOSPITAL[1])
        self.assertEqual(escalate_need(need), 0)      # too soon - checked once per interval
        RequesterNeed.objects.filter(pk=need.pk).update(created_at=timezone.now() - timedelta(hours=3))
        need.refresh_from_db()
        self.assertEqual(escalate_need(need), 1)
        self.assertTrue(BloodRequest.objects.filter(need=need, donor=late).exists())

    def test_housekeeping_escalates_and_reports_it(self):
        need = self.need(self.hospital, urgency='Normal')
        dispatch_need_to_matching_donors(need)
        self.backdate(need, 121)
        summary = run_housekeeping()
        self.assertEqual(summary['donors_alerted_in_new_waves'], 3)
        self.assertEqual(run_housekeeping()['donors_alerted_in_new_waves'], 0)

    def test_creating_a_request_through_the_view_alerts_only_the_first_wave(self):
        self.login('requester', self.hospital)
        self.client.post(reverse('new_request', args=[self.hospital.id]), {
            'required_blood_group': 'O+', 'required_units': 1,
            'date_and_time': '2030-01-01T10:00', 'urgency': 'Normal',
        })
        need = RequesterNeed.objects.get(requester=self.hospital)
        self.assertEqual(BloodRequest.objects.filter(need=need).count(), 5)


# =============================================================================
# Radius filter on the map page
# =============================================================================
class RadiusFilterTests(BaseCase):
    def setUp(self):
        super().setUp()
        self.hospital = self.requester(latitude=HOSPITAL[0], longitude=HOSPITAL[1])
        self.need_obj = self.need(self.hospital)
        for name, km in (('Near', 3), ('Middle', 8), ('Far', 18), ('Farther', 40)):
            self.donor(name, latitude=HOSPITAL[0] + km / 111.2, longitude=HOSPITAL[1])
        self.login('requester', self.hospital)
        self.url = reverse('get_donors_for_need', args=[self.hospital.id, self.need_obj.id])

    def test_page_offers_5_10_20_km_and_any_distance(self):
        html = self.client.get(self.url).content.decode()
        for km in (5, 10, 20):
            self.assertIn(f'data-radius="{km}"', html)
        self.assertIn('data-radius=""', html)

    def test_every_donor_is_sent_to_the_page_ranked_best_first(self):
        response = self.client.get(self.url)
        names = [d.name for d in response.context['donors']]
        self.assertEqual(names, ['Near', 'Middle', 'Far', 'Farther'])
        self.assertEqual([d.rank for d in response.context['donors']], [1, 2, 3, 4])
        self.assertEqual([m['rank'] for m in response.context['map_donors']], [1, 2, 3, 4])

    def test_distance_comes_from_haversine(self):
        response = self.client.get(self.url)
        near = response.context['donors'][0]
        self.assertAlmostEqual(near.distance, 3, delta=0.1)

    def test_each_card_carries_its_distance_for_the_filter(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn('data-distance="3.0', html)
        self.assertEqual(html.count('class="donor-card"'), 4)

    def test_why_this_rank_breakdown_is_shown(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Why this rank?')
        self.assertContains(response, '/ 40')
        self.assertContains(response, '/ 100')

    def test_radius_in_the_url_preselects_the_option(self):
        for km in (5, 10, 20):
            response = self.client.get(self.url, {'radius': km})
            self.assertEqual(response.context['selected_radius'], km)
            self.assertContains(response, f'const initialRadius = {km};')

    def test_unknown_radius_in_the_url_is_ignored(self):
        for bad in ('7', 'abc', '-5', '0', ''):
            response = self.client.get(self.url, {'radius': bad})
            self.assertIsNone(response.context['selected_radius'], bad)
            self.assertContains(response, 'const initialRadius = null;')

    def test_radius_options_come_from_settings(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context['radius_options'], [5, 10, 20])

    def test_leaflet_and_openstreetmap_are_used(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn('leaflet', html)
        self.assertIn('openstreetmap.org/copyright', html)
        self.assertIn('L.circle', html)

    def test_critical_request_is_labelled_on_the_page(self):
        critical = self.need(self.hospital, urgency='Critical')
        url = reverse('get_donors_for_need', args=[self.hospital.id, critical.id])
        self.assertContains(self.client.get(url), 'urgency-tag critical')


# =============================================================================
# Data migration: Emergency -> Critical
# =============================================================================
class EmergencyRenameMigrationTests(BaseCase):
    def test_existing_emergency_requests_become_critical(self):
        migration = importlib.import_module(
            'DONOR.migrations.0016_critical_urgency_and_attendant_documents')
        hospital = self.requester(urgency='Emergency')
        need = self.need(hospital)
        normal = self.need(hospital)
        RequesterNeed.objects.filter(pk=need.pk).update(urgency='Emergency')

        migration.emergency_to_critical(apps, None)

        need.refresh_from_db()
        normal.refresh_from_db()
        hospital.refresh_from_db()
        self.assertEqual(need.urgency, 'Critical')
        self.assertEqual(hospital.urgency, 'Critical')
        self.assertEqual(normal.urgency, 'Normal')

        migration.critical_to_emergency(apps, None)
        need.refresh_from_db()
        self.assertEqual(need.urgency, 'Emergency')
