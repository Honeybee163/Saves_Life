"""Tests for browser push notifications (views/push.py + hooks)."""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import BloodRequest, Doner, PushSubscription, Requester, RequesterNeed
from .views.notifications import (
    notify_donor_new_request,
    notify_requester_verification,
    notify_staff_new_requester,
)

VAPID = dict(VAPID_PUBLIC_KEY="BPUBLICKEY", VAPID_PRIVATE_KEY="PRIVATEKEY", VAPID_CLAIM_EMAIL="mailto:a@b.com")
WEBPUSH = "pywebpush.webpush"


def sub_payload(n=1):
    return {"endpoint": f"https://push.example.com/send/{n}", "keys": {"p256dh": "p" * 20, "auth": "a" * 10}}


def make_donor(email="d@example.com"):
    return Doner.objects.create(name="Donor", email=email, city="Lahore", blood_grp="O+", approximate_location="Lahore")


def make_requester(email="r@example.com", approved=True, rtype="hospital"):
    return Requester.objects.create(
        email=email, hospital_name="City Hospital", city="Lahore", requester_type=rtype,
        verification_status="Approved" if approved else "Pending",
    )


def make_need(requester, urgency="Critical"):
    return RequesterNeed.objects.create(
        requester=requester, required_blood_group="O+", required_units=2, urgency=urgency,
        date_and_time=timezone.now() + timedelta(hours=3),
    )


def post_json(client, url, data, **extra):
    return client.post(url, json.dumps(data), content_type="application/json", **extra)


@override_settings(**VAPID)
class SubscribeEndpointTests(TestCase):
    def test_requires_login(self):
        self.assertEqual(post_json(self.client, "/push/subscribe/", sub_payload()).status_code, 401)

    def test_donor_subscribes_and_resubscribe_moves_to_new_login(self):
        d1, d2 = make_donor("a@x.com"), make_donor("b@x.com")
        session = self.client.session
        session["donor_id"] = d1.id
        session.save()
        self.assertEqual(post_json(self.client, "/push/subscribe/", sub_payload()).status_code, 200)
        self.assertEqual(PushSubscription.objects.get().donor, d1)

        # Same phone, somebody else logs in -> the one row moves, never duplicates.
        session["donor_id"] = d2.id
        session.save()
        post_json(self.client, "/push/subscribe/", sub_payload())
        self.assertEqual(PushSubscription.objects.count(), 1)
        self.assertEqual(PushSubscription.objects.get().donor, d2)

    def test_rejects_bad_payload_and_http_endpoint(self):
        d = make_donor()
        s = self.client.session
        s["donor_id"] = d.id
        s.save()
        self.assertEqual(post_json(self.client, "/push/subscribe/", {"endpoint": "x"}).status_code, 400)
        bad = sub_payload()
        bad["endpoint"] = "http://insecure.example.com/1"
        self.assertEqual(post_json(self.client, "/push/subscribe/", bad).status_code, 400)

    def test_staff_subscription_uses_staff_header(self):
        user = get_user_model().objects.create_user("boss", password="x", is_staff=True)
        self.client.force_login(user)
        post_json(self.client, "/push/subscribe/", sub_payload(), HTTP_X_PUSH_AUDIENCE="staff")
        sub = PushSubscription.objects.get()
        self.assertEqual((sub.audience, sub.user), ("staff", user))

    def test_unsubscribe_only_by_owner(self):
        d1, d2 = make_donor("a@x.com"), make_donor("b@x.com")
        PushSubscription.objects.create(
            audience="donor", donor=d1, endpoint=sub_payload()["endpoint"],
            endpoint_hash=__import__("hashlib").sha256(sub_payload()["endpoint"].encode()).hexdigest(),
            p256dh="p", auth="a",
        )
        s = self.client.session
        s["donor_id"] = d2.id
        s.save()
        post_json(self.client, "/push/unsubscribe/", {"endpoint": sub_payload()["endpoint"]})
        self.assertEqual(PushSubscription.objects.count(), 1)   # not d2's -> untouched
        s["donor_id"] = d1.id
        s.save()
        post_json(self.client, "/push/unsubscribe/", {"endpoint": sub_payload()["endpoint"]})
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_public_key_and_service_worker(self):
        data = self.client.get("/push/public-key/").json()
        self.assertEqual(data, {"enabled": True, "publicKey": "BPUBLICKEY"})
        sw = self.client.get("/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertEqual(sw["Service-Worker-Allowed"], "/")
        self.assertIn("javascript", sw["Content-Type"])


@override_settings(**VAPID)
class SendingTests(TestCase):
    def _sub(self, **owner):
        n = PushSubscription.objects.count() + 1
        ep = f"https://push.example.com/send/{n}"
        return PushSubscription.objects.create(
            endpoint=ep, endpoint_hash=__import__("hashlib").sha256(ep.encode()).hexdigest(),
            p256dh="p", auth="a", **owner,
        )

    def test_new_request_pushes_to_donor_even_without_email(self):
        donor = make_donor()
        donor.email = ""
        self._sub(audience="donor", donor=donor)
        other = make_donor("other@x.com")
        self._sub(audience="donor", donor=other)
        need = make_need(make_requester())
        with mock.patch(WEBPUSH) as wp:
            notify_donor_new_request(donor, need.requester, need)
        self.assertEqual(wp.call_count, 1)   # only the targeted donor's phone
        sent = json.loads(wp.call_args.kwargs["data"])
        self.assertIn("CRITICAL", sent["title"])
        self.assertTrue(sent["urgent"])
        self.assertEqual(sent["url"], "/donor-dashboard/")

    def test_expired_subscription_is_deleted(self):
        from pywebpush import WebPushException
        donor = make_donor()
        self._sub(audience="donor", donor=donor)
        need = make_need(make_requester())
        gone = WebPushException("gone", response=mock.Mock(status_code=410))
        with mock.patch(WEBPUSH, side_effect=gone):
            notify_donor_new_request(donor, need.requester, need)
        self.assertEqual(PushSubscription.objects.count(), 0)

    def test_push_failure_never_breaks_the_caller(self):
        donor = make_donor()
        self._sub(audience="donor", donor=donor)
        need = make_need(make_requester())
        with mock.patch(WEBPUSH, side_effect=RuntimeError("boom")):
            notify_donor_new_request(donor, need.requester, need)   # must not raise
        self.assertEqual(PushSubscription.objects.count(), 1)       # transient error keeps it

    def test_staff_alert_reaches_only_active_staff(self):
        User = get_user_model()
        boss = User.objects.create_user("boss", password="x", is_staff=True)
        gone = User.objects.create_user("gone", password="x", is_staff=True, is_active=False)
        self._sub(audience="staff", user=boss)
        self._sub(audience="staff", user=gone)
        self._sub(audience="donor", donor=make_donor())
        req = make_requester(approved=False)
        with mock.patch(WEBPUSH) as wp:
            notify_staff_new_requester(req)
        self.assertEqual(wp.call_count, 1)
        sent = json.loads(wp.call_args.kwargs["data"])
        self.assertEqual(sent["url"], f"/staff/requesters/{req.id}/")

    def test_requester_gets_verification_push(self):
        req = make_requester()
        self._sub(audience="requester", requester=req)
        with mock.patch(WEBPUSH) as wp:
            notify_requester_verification(req, approved=True)
        self.assertEqual(wp.call_count, 1)

    @override_settings(VAPID_PUBLIC_KEY="", VAPID_PRIVATE_KEY="")
    def test_disabled_without_keys(self):
        donor = make_donor()
        self._sub(audience="donor", donor=donor)
        need = make_need(make_requester())
        with mock.patch(WEBPUSH) as wp:
            notify_donor_new_request(donor, need.requester, need)
        wp.assert_not_called()
        self.assertEqual(self.client.get("/push/public-key/").json()["enabled"], False)


@override_settings(**VAPID)
class EndToEndHooksTests(TestCase):
    def test_organisation_registration_alerts_staff_and_contact_flow_alerts_donor(self):
        User = get_user_model()
        boss = User.objects.create_user("boss", password="x", is_staff=True)
        ep = "https://push.example.com/send/boss"
        PushSubscription.objects.create(
            audience="staff", user=boss, endpoint=ep,
            endpoint_hash=__import__("hashlib").sha256(ep.encode()).hexdigest(), p256dh="p", auth="a",
        )
        req = make_requester(approved=False)
        with mock.patch(WEBPUSH) as wp:
            notify_staff_new_requester(req)
        self.assertEqual(wp.call_count, 1)

        # requester contacts a donor -> donor's phone gets the notification
        donor = make_donor()
        ep2 = "https://push.example.com/send/donor"
        PushSubscription.objects.create(
            audience="donor", donor=donor, endpoint=ep2,
            endpoint_hash=__import__("hashlib").sha256(ep2.encode()).hexdigest(), p256dh="p", auth="a",
        )
        req.verification_status = "Approved"
        req.save()
        need = make_need(req, urgency="Normal")
        session = self.client.session
        session["requester_id"] = req.id
        session["registration_role"] = "requester"
        session.save()
        with mock.patch(WEBPUSH) as wp:
            response = self.client.post(f"/contact-donor/{donor.id}/{req.id}/{need.id}/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(BloodRequest.objects.filter(donor=donor, need=need).exists())
        self.assertEqual(wp.call_count, 1)
