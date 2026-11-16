"""
Browser push notifications (Web Push / VAPID).

Works next to the existing emails: whenever the app emails a donor, requester
or admin, the same event also shows a notification on their phone - but only
if they pressed "Enable notifications" and allowed it in the browser.

Nothing here may ever break a page: sending is best-effort and every error is
logged and swallowed, exactly like the email helpers in notifications.py.
"""
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.contrib.staticfiles import finders
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST

from ..models import Doner, PushSubscription, Requester
from ..security import rate_limit

logger = logging.getLogger(__name__)

# Never wait long for a push service - the page that triggered it must stay fast.
PUSH_TIMEOUT_SECONDS = 5
# A subscription is dropped once its push service says it is gone for good.
GONE_STATUS_CODES = (404, 410)


def push_enabled():
    return bool(settings.VAPID_PRIVATE_KEY and settings.VAPID_PUBLIC_KEY)


def _endpoint_hash(endpoint):
    return hashlib.sha256(endpoint.encode()).hexdigest()


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def _send_one(subscription, payload):
    """Send to one subscription. Returns 'ok', 'gone' or 'error'."""
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info=subscription.subscription_info,
            data=json.dumps(payload),
            vapid_private_key=settings.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": settings.VAPID_CLAIM_EMAIL},
            timeout=PUSH_TIMEOUT_SECONDS,
            ttl=payload.get("ttl", 86400),
        )
        return "ok"
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in GONE_STATUS_CODES:
            return "gone"
        logger.warning("Push to subscription #%s failed: %s", subscription.pk, exc)
        return "error"
    except Exception:
        logger.exception("Unexpected error sending push to subscription #%s", subscription.pk)
        return "error"


def send_push_to_subscriptions(subscriptions, title, body, url="/", tag=None, urgent=False):
    """
    Push one notification to many devices. Returns how many were delivered.
    Expired subscriptions (browser data cleared / permission revoked) are
    deleted automatically.
    """
    if not push_enabled():
        return 0
    subscriptions = list(subscriptions)
    if not subscriptions:
        return 0

    payload = {
        "title": title,
        "body": body,
        "url": url,
        "tag": tag or "blood-connect",
        "urgent": bool(urgent),
        # Critical blood requests are worth keeping for a phone that is off.
        "ttl": 86400 if urgent else 3600,
    }

    # Phones of one donor are few, but a requester can alert 25 donors at once:
    # send in parallel so a request never waits 25 x network time.
    with ThreadPoolExecutor(max_workers=min(8, len(subscriptions))) as pool:
        results = list(pool.map(lambda s: _send_one(s, payload), subscriptions))

    gone_ids = [s.pk for s, r in zip(subscriptions, results) if r == "gone"]
    if gone_ids:
        PushSubscription.objects.filter(pk__in=gone_ids).delete()

    return results.count("ok")


def push_to_donor(donor, title, body, url="/donor-dashboard/", **kwargs):
    return _safe(PushSubscription.objects.filter(donor=donor), title, body, url, **kwargs)


def push_to_requester(requester, title, body, url="/", **kwargs):
    return _safe(PushSubscription.objects.filter(requester=requester), title, body, url, **kwargs)


def push_to_staff(title, body, url="/staff/", **kwargs):
    return _safe(PushSubscription.objects.filter(audience="staff", user__is_staff=True, user__is_active=True), title, body, url, **kwargs)


def _safe(queryset, title, body, url, **kwargs):
    """Push helpers are called from request code paths: they must never raise."""
    try:
        return send_push_to_subscriptions(queryset, title, body, url, **kwargs)
    except Exception:
        logger.exception("Push notification failed (%s)", title)
        return 0


# ---------------------------------------------------------------------------
# Endpoints used by static/DONOR/push.js
# ---------------------------------------------------------------------------
def _current_account(request):
    """
    Who is logged in right now? -> (audience, donor, requester, user) or None.

    Pages of the staff panel send "X-Push-Audience: staff", so an admin who is
    also logged in as a donor in the same browser gets the right one.
    """
    user = request.user
    staff_ok = user.is_authenticated and user.is_staff and user.is_active
    if staff_ok and request.headers.get("X-Push-Audience") == "staff":
        return "staff", None, None, user

    donor_id = request.session.get("donor_id")
    if donor_id:
        donor = Doner.objects.filter(id=donor_id).first()
        if donor:
            return "donor", donor, None, None

    requester_id = request.session.get("requester_id")
    if requester_id:
        requester = Requester.objects.filter(id=requester_id).first()
        if requester:
            return "requester", None, requester, None

    if staff_ok:
        return "staff", None, None, user
    return None


@require_GET
def push_public_key(request):
    """The public VAPID key the browser needs to subscribe."""
    return JsonResponse({"enabled": push_enabled(), "publicKey": settings.VAPID_PUBLIC_KEY})


@require_POST
@rate_limit("push-subscribe", limit=30, window=600, json=True)
def push_subscribe(request):
    if not push_enabled():
        return JsonResponse({"error": "Notifications are not configured on the server."}, status=503)

    account = _current_account(request)
    if account is None:
        return JsonResponse({"error": "Please log in first."}, status=401)
    audience, donor, requester, user = account

    try:
        data = json.loads(request.body.decode() or "{}")
        endpoint = data["endpoint"]
        p256dh = data["keys"]["p256dh"]
        auth = data["keys"]["auth"]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"error": "Invalid subscription."}, status=400)

    if not (isinstance(endpoint, str) and endpoint.startswith("https://") and len(endpoint) <= 2000):
        return JsonResponse({"error": "Invalid subscription."}, status=400)

    PushSubscription.objects.update_or_create(
        endpoint_hash=_endpoint_hash(endpoint),
        defaults={
            "audience": audience,
            "donor": donor,
            "requester": requester,
            "user": user,
            "endpoint": endpoint,
            "p256dh": str(p256dh)[:255],
            "auth": str(auth)[:255],
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:255],
        },
    )
    return JsonResponse({"ok": True})


@require_POST
@rate_limit("push-unsubscribe", limit=30, window=600, json=True)
def push_unsubscribe(request):
    """Forget this browser (turned off, or the person is logging out)."""
    try:
        endpoint = json.loads(request.body.decode() or "{}").get("endpoint", "")
    except (ValueError, AttributeError):
        endpoint = ""
    if endpoint:
        # Only the person who owns the subscription may remove it.
        account = _current_account(request)
        if account is not None:
            audience, donor, requester, user = account
            PushSubscription.objects.filter(
                endpoint_hash=_endpoint_hash(endpoint), audience=audience,
                donor=donor, requester=requester, user=user,
            ).delete()
    return JsonResponse({"ok": True})


@require_GET
def service_worker(request):
    """
    Serve the service worker from the site root (/sw.js). A worker can only
    control pages at or below its own URL, so it cannot live under /static/.
    """
    path = finders.find("DONOR/sw.js")
    if not path:
        return HttpResponse(status=404)
    with open(path, "rb") as handle:
        response = HttpResponse(handle.read(), content_type="application/javascript")
    response["Service-Worker-Allowed"] = "/"
    # Browsers must always re-check the worker so updates reach people quickly.
    response["Cache-Control"] = "no-cache"
    return response
