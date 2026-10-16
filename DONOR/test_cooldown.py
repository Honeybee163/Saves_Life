from datetime import date, timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Doner, add_months


class DonorCooldownAutoCalcTests(TestCase):
    def _payload(self, **extra):
        data = {
            "name": "Ali Khan", "email": "ali@example.com", "city": "Lahore",
            "blood_grp": "A+", "approximate_location": "Johar Town",
            "donor_availability": "Available",
            "password": "Str0ng-pass-91", "confirm_password": "Str0ng-pass-91",
        }
        data.update(extra)
        return data

    def test_reminder_is_two_months_after_last_donation(self):
        last = timezone.localdate() - timedelta(days=10)
        self.client.post(reverse("register_donor"), self._payload(last_donation_date=last.isoformat()))
        donor = Doner.objects.get(email="ali@example.com")
        self.assertEqual(donor.cooldown_reminder_due_on, add_months(last))
        self.assertEqual(donor.unavailable_until, add_months(last))
        self.assertEqual(donor.donor_availability, "Temporarily unavailable")

    def test_old_donation_sets_no_reminder(self):
        last = timezone.localdate() - timedelta(days=400)
        self.client.post(reverse("register_donor"), self._payload(last_donation_date=last.isoformat()))
        donor = Doner.objects.get(email="ali@example.com")
        self.assertIsNone(donor.cooldown_reminder_due_on)
        self.assertEqual(donor.donor_availability, "Available")

    def test_no_donation_date_leaves_it_empty(self):
        self.client.post(reverse("register_donor"), self._payload())
        self.assertIsNone(Doner.objects.get(email="ali@example.com").cooldown_reminder_due_on)

    def test_future_date_rejected(self):
        future = timezone.localdate() + timedelta(days=3)
        response = self.client.post(reverse("register_donor"), self._payload(last_donation_date=future.isoformat()))
        self.assertFalse(Doner.objects.exists())
        self.assertContains(response, "cannot be in the future")

    def test_html_in_name_is_rejected(self):
        self.client.post(reverse("register_donor"), self._payload(name="<script>alert(1)</script>"))
        self.assertFalse(Doner.objects.exists())

    def test_add_months_clamps_month_end(self):
        self.assertEqual(add_months(date(2026, 12, 31)), date(2027, 2, 28))
