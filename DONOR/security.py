"""
Security helpers: response headers and rate limiting.

Rate limiting uses Django's cache. The default cache is per-process memory,
which is fine for one server but is NOT shared between Vercel serverless
instances - for strict limits there, point CACHES at a shared store (Redis,
Upstash, or a database cache table).
"""
from functools import wraps

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render


# ---------------------------------------------------------------------------
# Headers
# ---------------------------------------------------------------------------
CSP = "; ".join(
    [
        "default-src 'self'",
        # The templates use inline <script>/<style>; move them to files and add
        # nonces to drop 'unsafe-inline' later.
        "script-src 'self' 'unsafe-inline' https://unpkg.com https://cdn.jsdelivr.net",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://unpkg.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data: blob: https://unpkg.com https://*.tile.openstreetmap.org",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)


class SecurityHeadersMiddleware:
    """Adds Content-Security-Policy and Permissions-Policy to every response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # The Django admin ships its own inline scripts; keep CSP off there.
        if not request.path.startswith(f"/{settings.ADMIN_URL}/"):
            response.setdefault("Content-Security-Policy", CSP)
        response.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()"
        )
        return response


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
def client_ip(request):
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def is_limited(scope, identifier, limit, window):
    """Count one hit; True when `identifier` exceeded `limit` hits in `window` seconds."""
    if not getattr(settings, "RATE_LIMIT_ENABLED", True):
        return False
    key = f"rl:{scope}:{identifier}"
    if cache.add(key, 1, window):
        return False
    try:
        return cache.incr(key) > limit
    except ValueError:  # key expired between add() and incr()
        cache.add(key, 1, window)
        return False


def rate_limit(scope, limit, window=60, methods=("POST",), json=False):
    """
    Decorator: at most `limit` requests per `window` seconds per client IP.
    Only the listed HTTP methods are counted (POST by default, so opening a
    page is never blocked).
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method in methods and is_limited(
                scope, client_ip(request), limit, window
            ):
                if json:
                    response = JsonResponse(
                        {"error": "Too many requests. Please slow down and try again shortly."},
                        status=429,
                    )
                else:
                    response = render(request, "429.html", status=429)
                response["Retry-After"] = str(window)
                return response
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
