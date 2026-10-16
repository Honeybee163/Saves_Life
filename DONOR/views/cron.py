"""
/cron/maintenance/ - the time-based jobs (expire unanswered blood requests,
send "you can donate again" emails) for hosts without a background worker,
such as Vercel. Point a scheduler at it:

  * Vercel Cron: add CRON_SECRET to the project's environment variables and
    list this path under "crons" in vercel.json; Vercel then sends
    "Authorization: Bearer <CRON_SECRET>" on every call.
  * Anything else: curl -H "Authorization: Bearer $CRON_SECRET" https://host/cron/maintenance/

The same jobs also run lazily whenever a donor / requester opens their pages
and via `python manage.py run_maintenance`, so nothing breaks if the
scheduler runs rarely - it only makes emails and expiries more punctual.
"""
import hmac

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from .matching import run_housekeeping


@require_http_methods(["GET", "POST"])
def cron_maintenance(request):
    secret = getattr(settings, "CRON_SECRET", "")
    if not secret:
        # Never leave an unauthenticated job trigger open.
        return JsonResponse({"error": "CRON_SECRET is not configured."}, status=503)

    supplied = request.headers.get("Authorization", "")
    if not hmac.compare_digest(supplied, f"Bearer {secret}"):
        return JsonResponse({"error": "Unauthorized."}, status=401)

    return JsonResponse({"ok": True, **run_housekeeping()})
