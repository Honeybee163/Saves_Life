from django.conf import settings


def site(request):
    return {
        "admin_url": f"/{settings.ADMIN_URL}/",
        "needs_geocode": bool(request.session.get("needs_geocode")),
    }
