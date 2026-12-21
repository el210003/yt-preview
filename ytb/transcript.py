"""Fetch a YouTube video's transcript (caption tracks) — no API key needed.

Phase 1 of issue #5: the transcript is the video's own caption track.
Phase 2 (audio -> speech-to-text) is **not** implemented here.

How the fetch works (the only path that returns a transcript without an
API key):

1. fetch the watch page with a desktop user agent,
2. take the innertube API key out of the page,
3. ask the innertube *player* endpoint for the video, using one of the
   known-good client versions in ``KNOWN_CLIENTS``,
4. pick a caption track and download its XML.

The obvious alternatives do **not** work and must not be used again:

- the watch page's own signed ``timedtext`` url (it carries ``signature=``
  and ``key=yt8``) answers 200 with an **empty body**,
- ``https://www.youtube.com/api/timedtext?lang=en&v=<id>`` answers 200 with
  an empty body as well,
- the innertube **WEB** client answers ``UNPLAYABLE`` (no caption tracks),
- ``get_transcript`` needs a PO token and answers 400.

A naive scrape therefore returns an empty transcript on *every* video and
looks like "this video has no captions" everywhere. That trap is why the
fetch below is explicit about which state it is in.

Every failure has its own state, so "the fetch is broken" is never
reported as "this video has no transcript":

===================  =========================================================
state                meaning
===================  =========================================================
``ok``               a transcript was fetched
``no_transcript``    the video is playable but has no caption track
``video_unavailable``  the video cannot be played (removed / private)
``fetch_broken``     every known-good client failed — YouTube changed
                     something
``network_error``    YouTube could not be reached at all
===================  =========================================================
"""

from __future__ import annotations

import html
import json
import re
import socket
import urllib.error
import urllib.request

WATCH_URL = "https://www.youtube.com/watch?v={video_id}"
PLAYER_URL = "https://www.youtube.com/youtubei/v1/player?key={api_key}"

# Known-good innertube clients, tried in this order. YouTube can retire a
# client version without notice (the answer becomes HTTP 400), so this list
# is short on purpose and kept in one place: when a version dies, add the
# next known-good one here. Verified working: ANDROID 20.10.38, 20.27.1
# and IOS 20.10.4. Dead versions to avoid: ANDROID 19.x/21.x(?), IOS
# 19.45.4, ANDROID_VR, TVHTML5 (403), WEB / MWEB (UNPLAYABLE),
# WEB_EMBEDDED_PLAYER (claims every video is unavailable).
KNOWN_CLIENTS = (
    ("ANDROID", "20.10.38"),
    ("IOS", "20.10.4"),
    ("ANDROID", "20.27.1"),
)

DEFAULT_TIMEOUT = 25

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_API_KEY_RE = re.compile(r'"INNERTUBE_API_KEY":\s*"([a-zA-Z0-9_-]+)"')
_CUE_RE = re.compile(r"<text\b([^>]*)>(.*?)</text>", re.S)
_ATTR_RE = re.compile(r'([a-zA-Z_]+)\s*=\s*"([^"]*)"')
_CONSENT_VALUE_RE = re.compile(r'name="v"\s+value="([^"]*)"')

# The caption text is entity-encoded twice ("&amp;#39;"), so it needs two
# rounds of unescaping - one round leaves "&amp;#39;" behind.
_UNAVAILABLE_RE = re.compile(
    r"unavailable|not available|no longer available|private|removed|terminated",
    re.I,
)


class TranscriptError(RuntimeError):
    """Base class for every failure of the transcript fetch.

    ``state`` is the value the API reports, ``status`` the HTTP status it
    is answered with, ``message`` the human readable text. They are kept
    apart on purpose: an empty transcript, a broken fetch and an
    unreachable network are three different situations.
    """

    state = "fetch_broken"
    status = 502
    message = ("The transcript fetch is currently broken - YouTube may have "
               "changed something.")


class NoTranscript(TranscriptError):
    state = "no_transcript"
    status = 404
    message = "This video has no transcript, so it cannot be summarized."


class VideoUnavailable(TranscriptError):
    state = "video_unavailable"
    status = 404
    message = "This video is not available."


class FetchBroken(TranscriptError):
    state = "fetch_broken"
    status = 502
    message = ("The transcript fetch is currently broken - YouTube may have "
               "changed something.")


class NetworkError(TranscriptError):
    state = "network_error"
    status = 502
    message = "Could not reach YouTube."


class InvalidVideoId(TranscriptError):
    state = "invalid_request"
    status = 400
    message = "missing or invalid video id"


class _HttpError(Exception):
    """An upstream answered with a non-2xx status."""

    def __init__(self, status: int, body: str = ""):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


# --------------------------------------------------------------------- http


def _http_get(url: str, headers: dict | None = None,
              timeout: float = DEFAULT_TIMEOUT) -> str:
    """GET *url* and return the body as text.

    Raises ``_HttpError`` for a non-2xx answer and ``NetworkError`` when
    the request itself failed (DNS, TLS, timeout).
    """
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise _HttpError(exc.code, _safe_body(exc)) from exc
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        raise NetworkError(f"could not reach YouTube: {exc}") from exc
    return raw.decode("utf-8", "replace")


def _http_post_json(url: str, payload: dict,
                    headers: dict | None = None,
                    timeout: float = DEFAULT_TIMEOUT) -> str:
    """POST *payload* as JSON and return the answer as text."""
    body = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise _HttpError(exc.code, _safe_body(exc)) from exc
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        raise NetworkError(f"could not reach YouTube: {exc}") from exc
    return raw.decode("utf-8", "replace")


def _safe_body(exc: urllib.error.HTTPError) -> str:
    """A short, harmless excerpt of an error body (never a credential)."""
    try:
        return exc.read().decode("utf-8", "replace")[:300]
    except Exception:  # noqa: BLE001 - the body is a nicety, never a must
        return ""


# ------------------------------------------------------------------- watch


def _needs_consent(page: str) -> bool:
    return 'action="https://consent.youtube.com/s"' in page


def _consent_value(page: str) -> str:
    match = _CONSENT_VALUE_RE.search(page)
    return match.group(1) if match else "cb"


def _fetch_watch_page(video_id: str, timeout: float = DEFAULT_TIMEOUT) -> str:
    """The watch page, with the EU consent cookie handled.

    Without the cookie the EU answers with the consent form instead of the
    page, and the innertube key cannot be read from it.
    """
    headers = {"User-Agent": DESKTOP_UA, "Accept-Language": "en-US,en;q=0.9"}
    url = WATCH_URL.format(video_id=video_id)
    page = _http_get(url, headers, timeout)
    if _needs_consent(page):
        headers = dict(headers)
        headers["Cookie"] = "CONSENT=YES+" + _consent_value(page)
        page = _http_get(url, headers, timeout)
    return page


def _extract_api_key(page: str) -> str:
    match = _API_KEY_RE.search(page)
    if not match:
        raise FetchBroken("no innertube api key in the watch page")
    return match.group(1)


# ------------------------------------------------------------------ player


def _player_payload(video_id: str, client_name: str, client_version: str) -> dict:
    return {
        "context": {"client": {"clientName": client_name,
                               "clientVersion": client_version}},
        "videoId": video_id,
    }


def _classify_player(player: dict) -> dict:
    """Say what a player response means.

    Returns a dict with a ``kind``:

    - ``ok``: caption tracks were found (the track list is in ``tracklist``),
    - ``no_transcript``: the video is playable but has no caption track,
    - ``unavailable``: the video itself cannot be played,
    - ``broken``: the response tells us nothing usable.
    """
    captions = player.get("captions")
    playability = player.get("playabilityStatus") or {}
    status = str(playability.get("status") or "")
    reason = str(playability.get("reason") or "")
    details = player.get("videoDetails") or {}

    if isinstance(captions, dict):
        tracklist = captions.get("playerCaptionsTracklistRenderer") or {}
        tracks = tracklist.get("captionTracks") or []
        if tracks:
            return {"kind": "ok", "tracklist": tracklist,
                    "title": str(details.get("title") or "")}

    if status == "OK" and details:
        # Playable video without a captions key: the video simply has no
        # transcript (verified on a video with captions disabled).
        return {"kind": "no_transcript", "reason": "playable video without caption tracks"}

    if status == "ERROR":
        if _UNAVAILABLE_RE.search(reason):
            return {"kind": "unavailable", "reason": reason}
        return {"kind": "broken", "reason": reason or "player error"}

    return {"kind": "broken",
            "reason": reason or status or "unknown player status"}


def _find_caption_tracks(api_key: str, video_id: str,
                         timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Ask the innertube player endpoint until one client answers.

    Every known-good client is tried in turn. A client that fails (HTTP
    error, malformed body, unusable player response) is remembered, the
    next one is tried. "Every client failed" is the *fetch broken* state -
    it is never reported as "this video has no transcript".
    """
    url = PLAYER_URL.format(api_key=api_key)
    headers = {"User-Agent": "python-requests/2.32.3"}
    reasons: list[str] = []
    saw_unavailable = False
    saw_network_error = False

    for client_name, client_version in KNOWN_CLIENTS:
        payload = _player_payload(video_id, client_name, client_version)
        try:
            raw = _http_post_json(url, payload, headers, timeout)
        except _HttpError as exc:
            reasons.append(f"{client_name} {client_version}: HTTP {exc.status}")
            continue
        except NetworkError as exc:
            saw_network_error = True
            reasons.append(f"{client_name} {client_version}: {exc}")
            continue

        try:
            player = json.loads(raw)
        except ValueError:
            reasons.append(f"{client_name} {client_version}: malformed response")
            continue
        if not isinstance(player, dict):
            reasons.append(f"{client_name} {client_version}: unexpected response")
            continue

        verdict = _classify_player(player)
        kind = verdict["kind"]
        if kind in ("ok", "no_transcript"):
            return verdict
        if kind == "unavailable":
            # Do not stop here: a retired client answers "this video is
            # unavailable" as well. Only when every client agrees is the
            # video really gone.
            saw_unavailable = True
            reasons.append(f"{client_name} {client_version}: {verdict['reason']}")
            continue
        reasons.append(f"{client_name} {client_version}: {verdict.get('reason') or kind}")

    detail = "; ".join(reasons)
    if saw_unavailable and not saw_network_error:
        raise VideoUnavailable(detail or "the video is unavailable")
    if saw_network_error and not saw_unavailable:
        raise NetworkError(detail)
    raise FetchBroken(detail or "every known-good innertube client failed")


# ------------------------------------------------------------------ tracks


def _runs_text(node) -> str:
    """Plain text of a YouTube 'runs' / 'simpleText' structure."""
    if not node:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if "simpleText" in node:
            return str(node.get("simpleText") or "")
        runs = node.get("runs")
        if isinstance(runs, list):
            return "".join(
                str(r.get("text", "")) for r in runs if isinstance(r, dict)
            )
    return ""


def _is_asr(track: dict) -> bool:
    return str(track.get("kind") or "").lower() == "asr"


def _pick_manual(tracks: list) -> dict | None:
    """The first hand-written track, else the first track at all.

    Auto-generated captions ("asr") are unpunctuated fragments and
    summarise badly, so a manual track of the same language always wins.
    """
    for track in tracks:
        if not _is_asr(track):
            return track
    return tracks[0] if tracks else None


def _tracks_of_language(tracks: list, language: str) -> list:
    language = (language or "").lower()
    return [t for t in tracks
            if str(t.get("languageCode") or "").lower() == language]


def _english_tracks(tracks: list) -> list:
    """English tracks, exact "en" first, then "en-*" variants."""
    exact = _tracks_of_language(tracks, "en")
    if exact:
        return exact
    return [t for t in tracks
            if str(t.get("languageCode") or "").lower().startswith("en-")]


def _default_track_index(tracklist: dict, count: int) -> int | None:
    """The video's own caption track, as the player says it.

    ``captionTracks`` is **not** ordered by relevance (on a real video
    track 0 was Albanian while English sat at index 10), so the index has
    to come from the player response.
    """
    audio_tracks = tracklist.get("audioTracks") or []
    for audio_track in audio_tracks:
        if not isinstance(audio_track, dict):
            continue
        index = audio_track.get("defaultCaptionTrackIndex")
        if isinstance(index, bool):
            continue
        if isinstance(index, int) and 0 <= index < count:
            return index
    return None


def select_caption_track(tracklist: dict) -> dict | None:
    """Pick the caption track to summarize.

    The rule: the video's own track (``defaultCaptionTrackIndex``), else
    an English track, else the first track. Within one language a manual
    track beats an auto-generated one.
    """
    tracks = tracklist.get("captionTracks") or []
    if not tracks:
        return None

    index = _default_track_index(tracklist, len(tracks))
    if index is not None:
        language = str(tracks[index].get("languageCode") or "")
        same_language = _tracks_of_language(tracks, language)
        chosen = _pick_manual(same_language) if same_language else None
        if chosen:
            return chosen

    english = _english_tracks(tracks)
    if english:
        chosen = _pick_manual(english)
        if chosen:
            return chosen

    return _pick_manual(tracks)


def track_language(track: dict) -> dict:
    """The language of the track that was actually used."""
    code = str(track.get("languageCode") or "").strip()
    name = _runs_text(track.get("name")).strip()
    return {"code": code, "name": name or code or "unknown",
            "autoGenerated": _is_asr(track)}


# ---------------------------------------------------------------- captions


def parse_caption_xml(xml_text: str) -> list[dict]:
    """Parse the caption XML into a list of cues.

    The text is entity-encoded twice, so it is unescaped twice; a line
    break inside a cue becomes a space.
    """
    cues: list[dict] = []
    for attrs, raw in _CUE_RE.findall(xml_text or ""):
        text = html.unescape(html.unescape(raw))
        text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
        text = text.replace("\\n", " ")
        text = re.sub(r"\s+", " ", text).strip()
        numbers = dict(_ATTR_RE.findall(attrs or ""))
        cues.append({
            "start": _as_float(numbers.get("start")),
            "duration": _as_float(numbers.get("dur")),
            "text": text,
        })
    return cues


def _as_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _caption_url(base_url: str) -> str:
    """The plain XML caption url (the srv3 variant is dropped)."""
    return re.sub(r"&fmt=[a-z0-9]+", "", base_url or "")


# ------------------------------------------------------------------- fetch


def fetch_transcript(video_id: str, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Fetch the transcript of *video_id*.

    Returns ``{"text", "words", "title", "language"}`` or raises a
    ``TranscriptError`` whose ``state`` says what went wrong.
    """
    video_id = (video_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise InvalidVideoId(f"invalid video id: {video_id!r}")

    page = _fetch_watch_page(video_id, timeout)
    api_key = _extract_api_key(page)
    verdict = _find_caption_tracks(api_key, video_id, timeout)

    if verdict["kind"] == "no_transcript":
        raise NoTranscript("the video is playable but has no caption track")

    tracklist = verdict["tracklist"]
    track = select_caption_track(tracklist)
    if track is None:
        raise NoTranscript("no usable caption track")

    base_url = track.get("baseUrl") or ""
    if not base_url:
        raise FetchBroken("the caption track has no url")
    xml_text = _http_get(_caption_url(base_url),
                          {"User-Agent": "python-requests/2.32.3"}, timeout)

    cues = parse_caption_xml(xml_text)
    text = " ".join(cue["text"] for cue in cues if cue["text"]).strip()
    if not text:
        # The track exists but carries no text: there is nothing to
        # summarize, which is "no transcript" and not a broken fetch.
        raise NoTranscript("the caption track is empty")

    return {
        "text": text,
        "words": len(text.split()),
        "title": verdict.get("title") or "",
        "language": track_language(track),
    }
