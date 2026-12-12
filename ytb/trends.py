"""Google Trends — trending-search keywords via the public RSS feed.

Stdlib only: urllib + xml.etree.ElementTree. The feed endpoint is
https://trends.google.com/trending/rss?geo=US which returns an RSS 2.0
document with one <item> per trending keyword. Approximate traffic lives
in the <ht:approx_traffic> element (namespace http://trends.google.com/trends).
"""

from __future__ import annotations

import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = "https://trends.google.com/trending/rss?geo={geo}"

# Some endpoints reject empty/default Python UAs; send a desktop one.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_HT_NS = "https://trends.google.com/trending/rss"


def fetch_trends(geo: str = "US", timeout: float = 10) -> list[dict]:
    """Return trending keywords as [{"keyword", "traffic", "link"}, ...].

    Never raises: network or parse errors are logged to stderr and an
    empty list is returned so the caller can serve a graceful response.
    """
    url = FEED_URL.format(geo=urllib.parse.quote(geo))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except Exception as exc:  # noqa: BLE001 — never crash the request
        print(f"[trends] fetch failed: {exc}", file=sys.stderr)
        return []

    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        print(f"[trends] parse failed: {exc}", file=sys.stderr)
        return []

    trends: list[dict] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if not title:
            continue
        traffic = (item.findtext(f"{{{_HT_NS}}}approx_traffic") or "").strip()
        link = (item.findtext(f".//{{{_HT_NS}}}news_item_url") or "").strip()
        if not link:
            link = (item.findtext("link") or "").strip()
        trends.append({"keyword": title, "traffic": traffic, "link": link})
    return trends