"""ytb.trends — Google Trends trending-search keywords (public RSS feed).

Stdlib only. Fetches https://trends.google.com/trending/rss?geo=<geo> with a
desktop User-Agent and parses the resulting RSS 2.0 document with
xml.etree.ElementTree.

Each trend item exposes the keyword title, its approximate traffic
("200K+", "100+", ...) and the first associated news article URL. On any
network, HTTP or parse error the function logs to stderr and returns an
empty list so the calling HTTP handler never has to handle an exception
from here.
"""

from __future__ import annotations

import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = "https://trends.google.com/trending/rss?geo={geo}"
FEED_TTL_SECONDS = 5 * 60  # trends don't refresh every minute; cache briefly

# A desktop UA: Google occasionally rejects or throtters requests with the
# default Python User-Agent.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_ACCEPT = "application/rss+xml, application/xml;q=0.9, */*;q=0.8"

# Namespace declared on the feed: xmlns:ht="https://trends.google.com/trending/rss"
HT_NS = "https://trends.google.com/trending/rss"

# Tiny TTL cache shared across requests in this process. Keyed by geo so
# different regions don't stomp each other.
_cache: dict[str, tuple[float, list[dict]]] = {}


def _log(msg: str) -> None:
    print(f"[trends] {msg}", file=sys.stderr)


def _normalize_geo(geo: str) -> str:
    """Lightly validate *geo*. Returns "" if it can't be used safely.

    Google Trends accepts ISO 3166-1 alpha-2 country codes (US, GB, JP, ...)
    plus some legacy tokens (GLOBAL, p1). We accept letters, digits and
    ``-_``, force uppercase, cap the length. Anything else becomes "" and
    the caller falls back to the default.
    """
    if not geo:
        return ""
    geo = geo.strip().upper()
    if not geo or len(geo) > 16:
        return ""
    if not all(ch.isalnum() or ch in "-_" for ch in geo):
        return ""
    return geo


def _http_get(url: str, timeout: float) -> str:
    """Fetch *url* and return the response body decoded as UTF-8.

    Raises ``urllib.error.URLError``/``HTTPError``/``TimeoutError``/``OSError``
    on transport problems and ``ValueError`` on non-2xx status.
    """
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": _ACCEPT},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise ValueError(f"HTTP {resp.status}")
        raw = resp.read()
    # The Google Trends feed is served as UTF-8; be explicit and tolerate
    # minor encoding glitches.
    return raw.decode("utf-8", errors="replace")


def _parse_feed(text: str) -> list[dict]:
    """Turn the RSS body into ``[{"keyword", "traffic", "link"}, ...]``."""
    root = ET.fromstring(text)
    items: list[dict] = []
    for item in root.iter("item"):
        keyword = (item.findtext("title") or "").strip()
        if not keyword:
            continue
        traffic = (item.findtext(f"{{{HT_NS}}}approx_traffic") or "").strip()
        # Prefer the first associated news article; spec fallback is the
        # item <link> (which on Google's feed is the feed URL itself).
        news_url = item.findtext(f".//{{{HT_NS}}}news_item_url") or ""
        link = news_url.strip()
        if not link:
            link = (item.findtext("link") or "").strip()
        items.append({"keyword": keyword, "traffic": traffic, "link": link})
    return items


def fetch_trends(geo: str = "US", timeout: float = 10) -> list[dict]:
    """Return trending keywords for *geo* as a list of dicts.

    Each dict has keys ``keyword``, ``traffic`` and ``link``. Network, HTTP
    and parse errors are logged to stderr and an empty list is returned;
    this function never raises into the request handler.
    """
    geo = _normalize_geo(geo) or "US"
    key = geo.lower()

    now = time.monotonic()
    cached = _cache.get(key)
    if cached and now - cached[0] < FEED_TTL_SECONDS:
        return list(cached[1])

    url = FEED_URL.format(geo=urllib.parse.quote(geo, safe=""))
    try:
        text = _http_get(url, timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
        _log(f"fetch failed for geo={geo}: {exc}")
        return []

    try:
        items = _parse_feed(text)
    except ET.ParseError as exc:
        _log(f"parse failed: {exc}")
        return []

    _cache[key] = (now, items)
    return items


def clear_cache() -> None:
    """Drop the in-memory cache. Exposed for tests and manual refreshes."""
    _cache.clear()
