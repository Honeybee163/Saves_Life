"""
Map tile proxy. The CARTO API key never reaches the browser: Leaflet requests
/map-tiles/<z>/<x>/<y>.png and this view fetches the tile with the key.
Without a key it falls back to OpenStreetMap's public tiles.
"""
import urllib.error
import urllib.request

from django.conf import settings
from django.http import Http404, HttpResponse

from ..security import rate_limit


@rate_limit("tiles", limit=600, window=60, methods=("GET",))
def map_tile(request, z, x, y):
    if not (0 <= z <= 20 and 0 <= x < 2**z and 0 <= y < 2**z):
        raise Http404
    key = getattr(settings, "CARTO_API_KEY", "")
    if key:
        url = f"https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png?key={key}"
    else:
        url = f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    req = urllib.request.Request(url, headers={"User-Agent": "blood-connect-app"})
    try:
        with urllib.request.urlopen(req, timeout=6) as upstream:  # noqa: S310 (fixed https hosts)
            body = upstream.read(300_000)
    except (urllib.error.URLError, TimeoutError):
        raise Http404
    response = HttpResponse(body, content_type="image/png")
    response["Cache-Control"] = "public, max-age=86400"
    return response
