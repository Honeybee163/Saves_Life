"""Custom error pages (shown when DEBUG is off)."""
from django.shortcuts import render


def page_not_found(request, exception=None):
    return render(request, "404.html", status=404)


def permission_denied(request, exception=None):
    return render(request, "403.html", status=403)


def bad_request(request, exception=None):
    return render(request, "400.html", status=400)


def server_error(request):
    # Kept dependency-free on purpose: this must work even when the app is broken.
    from django.http import HttpResponse
    from django.template import loader

    return HttpResponse(loader.render_to_string("500.html"), status=500)
