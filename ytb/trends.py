"""ytb.trends — Google Trends trending searches for a location and a category.

Two upstream sources are used:

* The public RSS feed ``https://trends.google.com/trending/rss?geo=<geo>``
  gives the general ("All categories") list for a location. It is small
  (about ten items) but it is plain XML, so it parses reliably.

* The trends HTML page ``https://trends.google.com/trending?geo=<geo>&category=<id>``
  gives the per-category list. The RSS feed *ignores* the category
  parameter (verified: ``?geo=US&category=18`` returns exactly the same
  items as ``?geo=US``), so the HTML page is the only source for
  categories. That page ships its data as an inline JSON payload inside an
  ``AF_initDataCallback({key: 'ds:0', ... data:[...]})`` call. We locate
  that call, take the balanced JSON value that follows ``data:`` and parse
  it with :mod:`json` — deliberately *not* with a loose regex over the raw
  HTML. Each row carries the list of categories it belongs to, so one page
  load is enough to serve any category.

The category *ids* are not stable over time (``18`` used to be "Travel",
today it is "Technology"), so the id -> name mapping is read from the
category menu that the page itself renders and cached; a static table is
only used as a last resort when the page cannot be reached.

Failure handling
-----------------
:class:`TrendsError` separates "the upstream call failed" (the HTTP layer
answers ``502``) from "the upstream worked but there is nothing to show"
(the HTTP layer answers ``200`` with an empty list). A body that cannot be
read at all (a truncated response, a captive portal, an error page served
with HTTP 200) is an upstream failure too - Google always publishes
trends, so an unreadable body is never reported as "no trends".

:class:`TrendsBusy` is raised when the server refuses to queue more
upstream requests. That is *not* an upstream failure: it is never cached
and the HTTP layer answers ``503`` with a ``Retry-After`` header.

:class:`TrendsUnreadable` is raised when the upstream answered but the
body could not be read. It is an upstream failure (``502``), but it is
not negatively cached either: the next request may well get a good body.

A category that cannot be read degrades to the general list and says so
via the ``"fallback"`` source; it never empties or breaks the general
list.

Outbound traffic is bounded on purpose: a bounded cache (max 64 entries),
a negative cache for failures (45 s), a semaphore that allows at most
``MAX_CONCURRENT_FETCHES`` simultaneous upstream requests and a short
upstream timeout. A burst of requests therefore cannot pin the server
threads nor hammer Google.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = "https://trends.google.com/trending/rss?geo={geo}"
PAGE_URL = "https://trends.google.com/trending?geo={geo}&category={category}"

FEED_TTL_SECONDS = 5 * 60  # trends don't refresh every minute; cache briefly
PAGE_TTL_SECONDS = 5 * 60
CATEGORY_MAP_TTL_SECONDS = 6 * 60 * 60  # the id -> name menu rarely changes
FAILURE_TTL_SECONDS = 45  # negative cache: fail fast while Google is down
MAX_CACHE_ENTRIES = 64  # bounded cache, oldest entry is evicted
MAX_CONCURRENT_FETCHES = 4  # at most N upstream requests in flight
FETCH_QUEUE_TIMEOUT = 5.0  # ... and wait at most this long for a slot
DEFAULT_TIMEOUT = 6.0  # upstream timeout for the request path
DEFAULT_GEO = "US"
ALL_CATEGORIES = "All"
MAX_BODY_BYTES = 8 * 1024 * 1024  # cap: the trends page is ~1.5 MB of HTML
EXPLORE_URL = "https://trends.google.com/trends/explore?q={query}&geo={geo}"

# Locations the UI offers. The server only ever talks to Google for one of
# these codes; anything else falls back to DEFAULT_GEO (see _normalize_geo).
# Keep this list and the <select id="trends-geo"> in static/index.html in
# sync - tests/test_trends.py asserts that they are identical.
SUPPORTED_GEOS = (
    "US",
    "TW",
    "HK",
    "JP",
    "GB",
    "KR",
    "DE",
    "FR",
    "SG",
    "AU",
    "CA",
    "IN",
    "IT",
    "ES",
    "BR",
    "MX",
)
_GEO_SET = frozenset(SUPPORTED_GEOS)

# Last-resort id -> name table. The live menu read from the Trends page is
# preferred; this only keeps the feature working when the page is
# unreachable. Ids are Google's, not ours - they may change upstream.
STATIC_CATEGORIES = {
    "Autos and Vehicles": 1,
    "Beauty and Fashion": 2,
    "Business and Finance": 3,
    "Entertainment": 4,
    "Food and Drink": 5,
    "Games": 6,
    "Health": 7,
    "Hobbies and Leisure": 8,
    "Jobs and Education": 9,
    "Law and Government": 10,
    "Other": 11,
    "Pets and Animals": 13,
    "Politics": 14,
    "Science": 15,
    "Shopping": 16,
    "Sports": 17,
    "Technology": 18,
    "Travel and Transportation": 19,
    "Climate": 20,
}

# A desktop UA: Google occasionally rejects or throttles requests with the
# default Python User-Agent.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_FEED_ACCEPT = "application/rss+xml, application/xml;q=0.9, */*;q=0.8"
_HTML_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

# Namespace declared on the feed: xmlns:ht="https://trends.google.com/trending/rss"
HT_NS = "https://trends.google.com/trending/rss"

_ALL_CATEGORY_KEYS = {"", "all", "all categories", "0", "*", "any"}

# The inline payload of the trends page: AF_initDataCallback({key: 'ds:0', ...
_DS_KEY_RE = re.compile(r"AF_initDataCallback\(\{\s*key:\s*['\"]ds:0['\"]")
# The category menu of the trends page.
_CATEGORY_MENU_RE = re.compile(r"<ul\b[^>]*aria-label=\"Category\"[^>]*>", re.IGNORECASE)
_LI_RE = re.compile(r"<li\b([^>]*)>(.*?)</li>", re.DOTALL)
_DATA_VALUE_RE = re.compile(r'data-value="(\d+)"')
_TAG_RE = re.compile(r"<[^>]+>")


class TrendsError(RuntimeError):
    """The upstream Trends source could not be read.

    Raised by the fetch helpers so the HTTP layer can answer ``502``
    instead of pretending that an outage means "there are no trends".
    """


class TrendsBusy(TrendsError):
    """The server is too busy to talk to Google right now.

    This is *not* an upstream failure: the upstream may be perfectly
    healthy, we simply refused to queue more requests. It is therefore
    never cached (a busy moment must not turn into a 45 s outage for that
    key) and the HTTP layer answers ``503`` with a ``Retry-After`` header
    instead of ``502``.
    """


class TrendsUnreadable(TrendsError):
    """The upstream answered, but its body could not be read.

    A truncated response, a captive portal or an error page served with
    HTTP 200 all look like this. It is an upstream failure (the HTTP
    layer answers ``502``) and it is never cached: an unreadable body
    says nothing about the next request.
    """


class _Entry:
    """One cache slot."""

    __slots__ = ("stamp", "items", "source", "error", "ttl")

    def __init__(self, stamp, items, source, error, ttl):
        self.stamp = stamp
        self.items = items
        self.source = source
        self.error = error
        self.ttl = ttl


# TTL cache shared across requests in this process. Keyed by
# (geo, category) so two locations - or two categories - never share an
# entry. Bounded: the oldest entry is evicted when the cap is reached.
_cache: dict[tuple[str, str], _Entry] = {}
_cache_lock = threading.Lock()
_key_locks: dict[tuple[str, str], threading.Lock] = {}

# Live id -> name menu per location (read from the Trends page).
_category_maps: dict[str, tuple[float, dict[str, int]]] = {}

# At most MAX_CONCURRENT_FETCHES upstream requests in flight.
_fetch_slots = threading.BoundedSemaphore(MAX_CONCURRENT_FETCHES)


def _log(msg: str) -> None:
    print(f"[trends] {msg}", file=sys.stderr)


# ---------------------------------------------------------------- geo


def _normalize_geo(geo: str) -> str:
    """Validate *geo* and return the code to use, or "" when unusable.

    Only the locations we support may reach the network, so an unknown
    code ("ZZZZ") is rejected here and the caller falls back to
    ``DEFAULT_GEO``. The syntax check keeps us safe against junk such as
    "../" or spaces.
    """
    if not geo:
        return ""
    geo = geo.strip().upper()
    if not geo or len(geo) > 16:
        return ""
    if not all(ch.isalnum() or ch in "-_" for ch in geo):
        return ""
    if geo not in _GEO_SET:
        return ""
    return geo


# ---------------------------------------------------------------- categories


def _category_key(value: str) -> str:
    """Normalise a user supplied category so it can be looked up."""
    text = (value or "").strip().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _resolve_category(geo: str, value: str, live_map: dict[str, int]) -> tuple[str, int | None]:
    """Map a requested category onto (canonical name, id).

    The live menu read from the Trends page wins; the static table is the
    fallback. Anything unknown resolves to "All" (id ``None``) instead of
    raising - the caller then serves the general list.
    """
    key = _category_key(value)
    if key in _ALL_CATEGORY_KEYS:
        return ALL_CATEGORIES, None

    if key.isdigit():
        cid = int(key)
        if cid == 0:
            return ALL_CATEGORIES, None
        for mapping in (live_map or {}, STATIC_CATEGORIES):
            for name, known in mapping.items():
                if known == cid:
                    return name, known
        return ALL_CATEGORIES, None

    for mapping in (live_map or {}, STATIC_CATEGORIES):
        for name, cid in mapping.items():
            if _category_key(name) == key:
                return name, cid
    return ALL_CATEGORIES, None


def _live_categories(geo: str) -> dict[str, int]:
    """The cached id -> name menu for *geo* (empty when unknown)."""
    entry = _category_maps.get(geo.lower())
    if not entry:
        return {}
    stamp, mapping = entry
    if time.monotonic() - stamp >= CATEGORY_MAP_TTL_SECONDS:
        return {}
    return mapping


def _store_live_categories(geo: str, mapping: dict[str, int]) -> None:
    if not mapping:
        return
    _category_maps[geo.lower()] = (time.monotonic(), dict(mapping))


# ---------------------------------------------------------------- http


def _http_get(url: str, timeout: float, accept: str = _FEED_ACCEPT) -> str:
    """Fetch *url* and return the response body decoded as UTF-8.

    Raises ``urllib.error.URLError``/``HTTPError``/``TimeoutError``/``OSError``
    on transport problems, ``ValueError`` on non-2xx status and
    :class:`TrendsBusy` when too many requests are already in flight.
    """
    if not _fetch_slots.acquire(timeout=FETCH_QUEUE_TIMEOUT):
        raise TrendsBusy("too many concurrent upstream requests")
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": _USER_AGENT, "Accept": accept},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise ValueError(f"HTTP {resp.status}")
            # Never read an unbounded body into memory.
            raw = resp.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raise ValueError(f"response larger than {MAX_BODY_BYTES} bytes")
    finally:
        _fetch_slots.release()
    # The Google Trends feed is served as UTF-8; be explicit and tolerate
    # minor encoding glitches.
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------- rss feed


def _items_from_root(root: ET.Element) -> list[dict]:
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


def _parse_feed(text: str) -> list[dict]:
    """Turn the RSS body into ``[{"keyword", "traffic", "link"}, ...]``.

    Malformed XML yields an empty list instead of raising: the parser is
    deliberately forgiving, the caller decides what a broken feed means.
    """
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []
    return _items_from_root(root)


# ---------------------------------------------------------------- trends page


def _extract_json_payload(doc: str, key: str = "ds:0"):
    """Return the JSON array that follows ``data:`` in an init callback.

    The payload is located by structure (the callback marker plus a
    balanced-bracket scan that respects strings) and then parsed with
    :mod:`json`. Returns ``None`` when it cannot be found.
    """
    match = _DS_KEY_RE.search(doc)
    if not match:
        return None
    start = doc.find("data:", match.end())
    if start < 0:
        return None
    start += len("data:")

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(doc)):
        char = doc[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(doc[start:index + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _label_text(body: str) -> str:
    """Readable text of a category chip."""
    text = _TAG_RE.sub(" ", body)
    text = html_lib.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip("-").strip()


def _parse_category_menu(doc: str) -> dict[str, int]:
    """Read the ``{name: id}`` category menu out of the trends page.

    The menu is a ``<ul aria-label="Category">`` with one ``<li
    data-value="<id>">`` per category; the visible label is the chip's
    text. When the ``aria-label`` is missing we fall back to the list that
    holds the "All categories" entry.
    """
    block = ""
    match = _CATEGORY_MENU_RE.search(doc)
    if match:
        end = doc.find("</ul>", match.end())
        block = doc[match.end():end if end > 0 else len(doc)]
    else:
        anchor = doc.find('data-value="0"')
        if anchor > 0:
            start = doc.rfind("<ul", 0, anchor)
            if start >= 0:
                end = doc.find("</ul>", anchor)
                block = doc[start:end if end > 0 else len(doc)]

    mapping: dict[str, int] = {}
    for item in _LI_RE.finditer(block):
        attrs, body = item.group(1), item.group(2)
        value = _DATA_VALUE_RE.search(attrs)
        if not value:
            continue
        name = _label_text(body)
        if not name or name == "All categories":
            continue
        mapping[name] = int(value.group(1))
    return mapping


def _format_traffic(value) -> str:
    """Format a raw search count the way Google's feed does ("500K+")."""
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return ""
    if value >= 1_000_000:
        return f"{value / 1_000_000:g}M+"
    if value >= 1_000:
        return f"{value // 1_000}K+"
    return f"{value}+"


def _parse_trends_page(doc: str) -> tuple[list[dict], dict[str, int]]:
    """Parse the trends HTML page.

    Returns ``(rows, category_menu)`` where each row is
    ``{"keyword", "traffic", "link", "categories"}``. Raises
    :class:`TrendsError` when the payload is missing or unusable.
    """
    payload = _extract_json_payload(doc)
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        raise TrendsError("trends page payload not found")

    rows: list[dict] = []
    for entry in payload[1]:
        if not isinstance(entry, list) or not entry:
            continue
        title = entry[0]
        if not isinstance(title, str) or not title.strip():
            continue
        traffic = _format_traffic(entry[6] if len(entry) > 6 else None)
        categories: list[int] = []
        if len(entry) > 10 and isinstance(entry[10], list):
            categories = [c for c in entry[10] if isinstance(c, int) and not isinstance(c, bool)]
        rows.append(
            {
                "keyword": title.strip(),
                "traffic": traffic,
                "link": "",
                "categories": categories,
            }
        )

    if not rows:
        raise TrendsError("trends page payload contained no rows")

    return rows, _parse_category_menu(doc)


# ---------------------------------------------------------------- cache


def _cache_get(key: tuple[str, str]) -> _Entry | None:
    now = time.monotonic()
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        if now - entry.stamp >= entry.ttl:
            return None
        return entry


def _cache_put(key: tuple[str, str], entry: _Entry) -> None:
    with _cache_lock:
        if key not in _cache and len(_cache) >= MAX_CACHE_ENTRIES:
            oldest = min(_cache, key=lambda k: _cache[k].stamp)
            _cache.pop(oldest, None)
        _cache[key] = entry
        # NOTE: the per-key locks are never popped. A lock that is dropped
        # while a thread is about to enter it breaks the single-flight
        # guarantee (two callers would then fetch the same key). The lock
        # table is bounded anyway: the key space is the allow-listed
        # locations x the resolved category names.


def _key_lock(key: tuple[str, str]) -> threading.Lock:
    with _cache_lock:
        lock = _key_locks.get(key)
        if lock is None:
            lock = _key_locks[key] = threading.Lock()
        return lock


def _cached(
    key: tuple[str, str],
    loader,
    ttl: float,
    failure_ttl: float,
    fallback_ttl: float | None = None,
    refresh: bool = False,
):
    """Run *loader* through the shared cache.

    Concurrent callers of the same key share one upstream request (the
    per-key lock); failures are cached for *failure_ttl* so an outage
    fails fast instead of hammering Google. A degraded result (the
    general list standing in for a broken category) is only cached for
    *fallback_ttl*, so it does not stay sticky for the whole TTL.

    With *refresh* the cached entry is ignored (but the fresh value is
    written back) - that is what the "↻ Refresh" button uses.

    A :class:`TrendsBusy` rejection is never cached: a busy moment is not
    an upstream failure and must not poison the key. Neither is a
    :class:`TrendsUnreadable` body: the upstream answered, the body was
    simply unreadable, and the next request may well get a good one.
    """
    if not refresh:
        entry = _cache_get(key)
        if entry is not None:
            if entry.error is not None:
                raise TrendsError(entry.error)
            return entry.items, entry.source

    with _key_lock(key):
        if not refresh:
            entry = _cache_get(key)
            if entry is not None:
                if entry.error is not None:
                    raise TrendsError(entry.error)
                return entry.items, entry.source

        try:
            items, source = loader()
        except TrendsBusy:
            # Busy is not a failure of the upstream - never cache it.
            raise
        except TrendsUnreadable:
            # The upstream answered but the body was unreadable - never
            # cache it either.
            raise
        except TrendsError as exc:
            _cache_put(key, _Entry(time.monotonic(), None, None, str(exc), failure_ttl))
            raise

        # The stamp is taken *after* the fetch, so a slow request does not
        # eat into the TTL.
        stamp = time.monotonic()
        entry_ttl = fallback_ttl if (source == "fallback" and fallback_ttl) else ttl
        _cache_put(key, _Entry(stamp, items, source, None, entry_ttl))
        return items, source


# ---------------------------------------------------------------- fetching


def _explore_url(geo: str, keyword: str) -> str:
    """A real per-item link: the Trends explore page for *keyword*.

    The RSS feed's own ``<link>`` is the feed URL for every single item,
    so it carries no information; when there is no news article we hand
    out this per-keyword link instead.
    """
    return EXPLORE_URL.format(
        query=urllib.parse.quote(keyword, safe=""),
        geo=urllib.parse.quote(geo, safe=""),
    )


def _is_feed_link(link: str) -> bool:
    """True for the shared feed URL that every RSS item carries."""
    return "/trending/rss" in (link or "")


def _load_rss(geo: str, timeout: float) -> tuple[list[dict], str]:
    """Fetch and parse the RSS feed for *geo*."""
    url = FEED_URL.format(geo=urllib.parse.quote(geo, safe=""))
    try:
        text = _http_get(url, timeout, accept=_FEED_ACCEPT)
    except TrendsError:
        raise
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
        raise TrendsError(f"RSS fetch failed for geo={geo}: {exc}") from exc

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        # The body could not be read. That is an upstream failure (502),
        # not "there are no trends" - Google always publishes trends, so an
        # unreadable body is a captive portal, a truncated response or an
        # error page served with HTTP 200. It is not cached: the next
        # request may well get a good one.
        message = f"the RSS feed for geo={geo} could not be read: {exc}"
        _log(message)
        raise TrendsUnreadable(message) from exc

    items = _items_from_root(root)
    for item in items:
        if not item["link"] or _is_feed_link(item["link"]):
            item["link"] = _explore_url(geo, item["keyword"])
    return items, "rss"


def _load_category(
    geo: str,
    name: str,
    cid: int,
    timeout: float,
    refresh: bool = False,
) -> tuple[list[dict], str]:
    """Fetch the per-category page and return its rows."""
    url = PAGE_URL.format(
        geo=urllib.parse.quote(geo, safe=""),
        category=urllib.parse.quote(str(cid), safe=""),
    )
    try:
        text = _http_get(url, timeout, accept=_HTML_ACCEPT)
    except TrendsBusy:
        # Busy is not a broken category: let it through so the client can
        # retry instead of silently getting the general list.
        raise
    except TrendsError as exc:
        _log(f"category page failed for geo={geo} category={name}: {exc}")
        return _fallback_to_general(geo, timeout, refresh)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
        _log(f"category page failed for geo={geo} category={name}: {exc}")
        return _fallback_to_general(geo, timeout, refresh)

    try:
        rows, live_map = _parse_trends_page(text)
    except TrendsError as exc:
        _log(f"category page parse failed for geo={geo} category={name}: {exc}")
        return _fallback_to_general(geo, timeout, refresh)

    if live_map:
        _store_live_categories(geo, live_map)
        # Ids change upstream: prefer the id the page itself uses.
        cid = live_map.get(name, cid)

    selected = [row for row in rows if cid in row["categories"]]
    if not selected:
        _log(f"category page had no rows for geo={geo} category={name} (id={cid})")
        return _fallback_to_general(geo, timeout, refresh)

    return (
        [
            {
                "keyword": r["keyword"],
                "traffic": r["traffic"],
                "link": r["link"] or _explore_url(geo, r["keyword"]),
            }
            for r in selected
        ],
        "category",
    )


def _fallback_to_general(geo: str, timeout: float, refresh: bool = False) -> tuple[list[dict], str]:
    """Serve the general list when a category cannot be read.

    Raises :class:`TrendsError` when even the general list is unavailable.
    """
    items = fetch_trends(geo, timeout, refresh=refresh)
    return items, "fallback"


def fetch_trends(
    geo: str = "US",
    timeout: float = DEFAULT_TIMEOUT,
    refresh: bool = False,
) -> list[dict]:
    """Return the general ("All categories") trending keywords for *geo*.

    Each dict has keys ``keyword``, ``traffic`` and ``link``. Raises
    :class:`TrendsError` when the upstream call fails (the HTTP layer then
    answers ``502``) or :class:`TrendsBusy` when the server is too busy
    (answered with ``503``); returns an empty list when the feed is fine
    but has no items.
    """
    geo = _normalize_geo(geo) or DEFAULT_GEO
    key = (geo.lower(), "all")
    items, _ = _cached(
        key,
        lambda: _load_rss(geo, timeout),
        FEED_TTL_SECONDS,
        FAILURE_TTL_SECONDS,
        refresh=refresh,
    )
    return items


def fetch_category_trends(
    geo: str = "US",
    category: str = ALL_CATEGORIES,
    timeout: float = DEFAULT_TIMEOUT,
    refresh: bool = False,
) -> tuple[list[dict], str]:
    """Return ``(items, source)`` for a location and a category.

    ``source`` is ``"rss"`` for the general list, ``"category"`` when the
    per-category page was used and ``"fallback"`` when the category could
    not be read and the general list was served instead. Raises
    :class:`TrendsError` when nothing at all could be fetched and
    :class:`TrendsBusy` when the server was too busy to try.
    """
    geo = _normalize_geo(geo) or DEFAULT_GEO
    name, cid = _resolve_category(geo, category, _live_categories(geo))
    if cid is None:
        items = fetch_trends(geo, timeout, refresh=refresh)
        return items, "rss"

    key = (geo.lower(), name.lower())
    return _cached(
        key,
        lambda: _load_category(geo, name, cid, timeout, refresh),
        PAGE_TTL_SECONDS,
        FAILURE_TTL_SECONDS,
        fallback_ttl=FAILURE_TTL_SECONDS,
        refresh=refresh,
    )


def get_trends(
    geo: str = "US",
    category: str = ALL_CATEGORIES,
    timeout: float = DEFAULT_TIMEOUT,
    refresh: bool = False,
) -> dict:
    """Build the payload served by ``GET /api/trends``.

    Invalid input never raises: an unknown location falls back to
    ``DEFAULT_GEO`` and an unknown category to "All". The payload always
    has a ``trends`` list; ``source`` says where the data came from
    (``"rss"``, ``"category"`` or ``"fallback"``). With *refresh* the
    server-side cache is bypassed (the fresh value is written back).
    """
    geo = _normalize_geo(geo) or DEFAULT_GEO
    name, cid = _resolve_category(geo, category, _live_categories(geo))

    if cid is None:
        items = fetch_trends(geo, timeout, refresh=refresh)
        source = "rss"
        category_unavailable = False
    else:
        items, source = fetch_category_trends(geo, name, timeout, refresh=refresh)
        category_unavailable = source == "fallback"
        # The page may have told us a newer id for this category (ids are
        # not stable); report the id that was actually used.
        live_name, live_cid = _resolve_category(geo, name, _live_categories(geo))
        if live_cid is not None:
            name, cid = live_name, live_cid

    live = _live_categories(geo)
    categories = [
        {"id": cid_, "name": label}
        for label, cid_ in sorted(live.items(), key=lambda kv: kv[1])
    ]
    if not categories:
        categories = [
            {"id": cid_, "name": label}
            for label, cid_ in sorted(STATIC_CATEGORIES.items(), key=lambda kv: kv[1])
        ]

    return {
        "trends": items,
        "geo": geo,
        "category": name if cid is not None else ALL_CATEGORIES,
        "categoryId": cid,
        "source": source,
        "categoryUnavailable": category_unavailable,
        "categories": categories,
    }


def clear_cache() -> None:
    """Drop the in-memory caches. Exposed for tests and manual refreshes."""
    with _cache_lock:
        _cache.clear()
        _key_locks.clear()
    _category_maps.clear()
