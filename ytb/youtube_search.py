"""Live YouTube search via scraping of the public results page.

No API key needed: we fetch ``https://www.youtube.com/results?search_query=...``
and parse the embedded ``ytInitialData`` JSON. Results are cached briefly so
typing in the search box doesn't hammer YouTube.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request

SEARCH_URL = "https://www.youtube.com/results?search_query={query}"

_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
    "Cookie": "CONSENT=YES+cb; SOCS=CAI",
}

_CACHE: dict[str, tuple[float, list[dict]]] = {}
CACHE_TTL_SECONDS = 300
_DESC_CACHE: dict[str, str] = {}

_AGE_RE = re.compile(r"(\d+)\s*(seconds?|minutes?|hours?|days?|weeks?|months?|years?|secs?|mins?|hrs?|wks?|mos?|yrs?|y|d|h|w|m)\s*ago", re.I)
_UNIT_DAYS = {"sec": 0, "second": 0, "min": 0, "minute": 0, "h": 0, "hr": 0, "hour": 0,
              "d": 1, "day": 1, "w": 7, "wk": 7, "week": 7, "m": 0, "mo": 30,
              "month": 30, "y": 365, "yr": 365, "year": 365}


class YouTubeSearchError(RuntimeError):
    pass


def _fetch_url(url: str) -> str:
    req = urllib.request.Request(url, headers=_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        raise YouTubeSearchError(f"could not reach YouTube: {exc}") from exc


def _fetch_html(query: str) -> str:
    return _fetch_url(SEARCH_URL.format(query=urllib.parse.quote_plus(query)))


def _extract_initial_data(html: str) -> dict:
    match = re.search(r"var ytInitialData\s*=\s*(\{.+?\});\s*</script>", html, re.S)
    if not match:
        match = re.search(r"ytInitialData\s*=\s*(\{.+?\});", html, re.S)
    if not match:
        raise YouTubeSearchError("YouTube page format changed (ytInitialData not found)")
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise YouTubeSearchError(f"could not parse YouTube data: {exc}") from exc


def _find_video_renderers(node, out: list[dict]):
    """Recursively collect every videoRenderer object in the data tree."""
    if isinstance(node, dict):
        if "videoRenderer" in node and isinstance(node["videoRenderer"], dict):
            out.append(node["videoRenderer"])
        else:
            for value in node.values():
                _find_video_renderers(value, out)
    elif isinstance(node, list):
        for value in node:
            _find_video_renderers(value, out)


def _text(node) -> str:
    """Extract plain text from a YouTube 'runs'/'simpleText' structure."""
    if not node:
        return ""
    if isinstance(node, str):
        return node
    if "simpleText" in node:
        return str(node["simpleText"])
    runs = node.get("runs")
    if isinstance(runs, list):
        return "".join(str(r.get("text", "")) for r in runs if isinstance(r, dict))
    return ""


def _age_days(published: str, views: str = "") -> int | None:
    """Convert a relative publish time to approximate days-ago for sorting.

    Live videos ("... watching") sort as newest (-1). Unparseable/absent
    dates return None and sort last.
    """
    text = (published or "").strip().lower()
    if not text:
        return -1 if "watching" in (views or "").lower() else None
    match = _AGE_RE.search(text)
    if not match:
        return None
    amount = int(match.group(1))
    unit = match.group(2).lower().rstrip("s")  # months->month, yrs->yr, wks->wk
    days = _UNIT_DAYS.get(unit)
    if days is None:
        return None
    return amount * days


def _parse_renderer(vr: dict) -> dict | None:
    video_id = str(vr.get("videoId", "") or "")
    title = _text(vr.get("title"))
    if not video_id or not title:
        return None

    channel = _text(vr.get("ownerText")) or _text(vr.get("longBylineText"))
    published = _text(vr.get("publishedTimeText"))
    views = _text(vr.get("viewCountText"))
    duration = _text(vr.get("lengthText"))
    age_days = _age_days(published, views)

    snippet = _text(vr.get("descriptionSnippet"))
    if not snippet:
        snippets = vr.get("detailedMetadataSnippets")
        if isinstance(snippets, list) and snippets:
            snippet = _text(snippets[0].get("snippetText"))

    thumbnail = ""
    thumbs = (vr.get("thumbnail") or {}).get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        thumbnail = str(thumbs[-1].get("url", ""))

    return {
        "title": title,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "channel": channel,
        "date": published,          # relative, e.g. "3 years ago"
        "snippet": snippet,
        "thumbnail": thumbnail,
        "source": "youtube",
        "views": views,
        "duration": duration,
        "age_days": age_days,
    }


def fetch_full_description(video_id: str) -> str:
    """Fetch a video's watch page and return its complete description.

    Uses JSONDecoder.raw_decode on ytInitialPlayerResponse, which is robust
    against the huge embedded JSON blob.
    """
    if video_id in _DESC_CACHE:
        return _DESC_CACHE[video_id]

    url = f"https://www.youtube.com/watch?v={video_id}&hl=en"
    html = _fetch_url(url)

    marker = html.find("ytInitialPlayerResponse")
    if marker == -1:
        raise YouTubeSearchError("watch page format changed (ytInitialPlayerResponse not found)")
    brace = html.find("{", marker)
    if brace == -1:
        raise YouTubeSearchError("watch page format changed (no player response JSON)")
    try:
        player, _ = json.JSONDecoder().raw_decode(html[brace:])
    except json.JSONDecodeError as exc:
        raise YouTubeSearchError(f"could not parse player response: {exc}") from exc

    details = player.get("videoDetails") or {}
    description = str(details.get("shortDescription", "") or "")
    if not description:
        # Fallbacks: microformat description, then plain description.
        micro = ((player.get("microformat") or {}).get("playerMicroformatRenderer") or {})
        desc_node = micro.get("description")
        if isinstance(desc_node, dict):
            description = str(desc_node.get("content") or desc_node.get("simpleText") or "")
        elif isinstance(desc_node, str):
            description = desc_node
    if not description:
        description = str(details.get("description", "") or "")
    _DESC_CACHE[video_id] = description
    return description


def search_youtube(query: str, limit: int = 20) -> list[dict]:
    """Search YouTube for *query*; returns a list of result dicts (cached)."""
    query = query.strip()
    if not query:
        return []

    key = query.lower()
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < CACHE_TTL_SECONDS:
        return cached[1][:limit]

    html = _fetch_html(query)
    data = _extract_initial_data(html)

    renderers: list[dict] = []
    _find_video_renderers(data, renderers)

    results: list[dict] = []
    seen: set[str] = set()
    for vr in renderers:
        item = _parse_renderer(vr)
        if item and item["url"] not in seen:
            seen.add(item["url"])
            results.append(item)
        if len(results) >= limit:
            break

    if not results:
        raise YouTubeSearchError("no video results found (page layout may have changed)")

    _CACHE[key] = (now, results)
    return results[:limit]