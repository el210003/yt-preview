#!/usr/bin/env python3
"""YouTube Title Browser — entry point.

Serves a local web UI that searches YouTube live (public results pages,
no API key) and lets you browse, preview and open videos.

Usage:
    python app.py [--port 8000] [--host 127.0.0.1]
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import mimetypes
import os
import re
import sys
import urllib.parse
from email.utils import parsedate_to_datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from ytb.summarizer import (
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_MAX_TRANSCRIPT_CHARS,
    ENV_MODEL,
    SummarizerError,
    clear_cache as clear_summary_cache,
    config_file_path,
    get_summary,
    load_config,
    load_file_config,
    missing_parts,
    save_config,
)
from ytb.trends import TrendsBusy, TrendsError, get_trends
from ytb.transcript import TranscriptError
from ytb.youtube_search import YouTubeSearchError, fetch_full_description, search_youtube


def _static_dir() -> str:
    """The directory of the served assets.

    In a frozen build (PyInstaller one-file) the code runs from a temporary
    extraction directory; the assets are bundled there under ``static/``.
    """
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
        bundled = os.path.join(base, "static")
        if os.path.isdir(bundled):
            return bundled
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


STATIC_DIR = _static_dir()

# The files that make up a "build". Whenever one of them changes the build
# id changes, so a browser can tell an old client from the current one.
BUILD_ASSETS = ("index.html", "app.js", "style.css")

# Placeholder in static/index.html - replaced with the build id on the way
# out. It is only a diagnostic: the client compares the build id it reads
# from its own script url with the one the server reports at runtime.
BUILD_ID_PLACEHOLDER = "__BUILD_ID__"

# Static files must never be served from a stale browser cache: an old
# app.js running against new markup is what made the trending button look
# dead (issue #3). "no-cache, must-revalidate" still allows a conditional
# request, so an unchanged file is answered with 304 instead of its body.
STATIC_CACHE_CONTROL = "no-cache, must-revalidate"

_BUILD_ID = "dev"
_BUILD_SIGNATURE = None


def _asset_signature():
    """(name, mtime, size) of every build asset - a cheap change detector."""
    signature = []
    for name in BUILD_ASSETS:
        try:
            stat = os.stat(os.path.join(STATIC_DIR, name))
        except OSError:
            signature.append((name, 0, -1))
        else:
            signature.append((name, stat.st_mtime_ns, stat.st_size))
    return tuple(signature)


def build_id():
    """Short hash of the served assets.

    It changes as soon as one of the assets changes, which is what makes
    the client/server build comparison meaningful.
    """
    global _BUILD_ID, _BUILD_SIGNATURE
    signature = _asset_signature()
    if signature != _BUILD_SIGNATURE:
        digest = hashlib.sha256()
        for name in BUILD_ASSETS:
            digest.update(name.encode("utf-8"))
            try:
                with open(os.path.join(STATIC_DIR, name), "rb") as fh:
                    digest.update(fh.read())
            except OSError:
                pass
        _BUILD_ID = digest.hexdigest()[:12]
        _BUILD_SIGNATURE = signature
    return _BUILD_ID


def make_handler():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            self._cache_control = None
            super().__init__(*args, directory=STATIC_DIR, **kwargs)

        def log_message(self, fmt, *args):  # quieter logs
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/"):
                self._cache_control = None
                if path == "/api/youtube":
                    return self._api_youtube(parsed)
                if path == "/api/description":
                    return self._api_description(parsed)
                if path == "/api/trends":
                    return self._api_trends(parsed)
                if path == "/api/summary":
                    return self._api_summary(parsed)
                if path == "/api/version":
                    return self._api_version(parsed)
                if path == "/api/settings":
                    return self._api_settings_get()
                return super().do_GET()
            self._cache_control = STATIC_CACHE_CONTROL
            if path in ("/", "/index.html"):
                return self._send_index()
            return super().do_GET()

        def do_HEAD(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/api/version":
                self._cache_control = None
                return self._api_version(parsed)
            if path.startswith("/api/"):
                self._cache_control = None
                return super().do_HEAD()
            self._cache_control = STATIC_CACHE_CONTROL
            if path in ("/", "/index.html"):
                return self._send_index(head_only=True)
            return super().do_HEAD()

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            self._cache_control = None
            if path == "/api/settings":
                return self._api_settings_save()
            return self._send_json({"error": "not found"}, status=404)

        def end_headers(self):
            # The cache policy is chosen per request: static files have to be
            # revalidated (issue #3), the JSON API keeps its own behaviour.
            policy = getattr(self, "_cache_control", None)
            if policy:
                self.send_header("Cache-Control", policy)
            super().end_headers()

        def _api_youtube(self, parsed):
            qs = urllib.parse.parse_qs(parsed.query)
            query = (qs.get("q") or [""])[0].strip()
            if not query:
                return self._send_json({"error": "missing query"}, status=400)
            try:
                limit = min(int((qs.get("limit") or ["20"])[0] or 20), 50)
            except ValueError:
                limit = 20
            try:
                results = search_youtube(query, limit=limit)
            except YouTubeSearchError as exc:
                return self._send_json({"error": str(exc)}, status=502)
            except Exception as exc:  # noqa: BLE001 — never drop the connection
                return self._send_json({"error": f"YouTube search error: {exc}"}, status=502)
            return self._send_json({"results": results})

        def _api_description(self, parsed):
            qs = urllib.parse.parse_qs(parsed.query)
            video_id = (qs.get("v") or [""])[0].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                return self._send_json({"error": "invalid video id"}, status=400)
            try:
                description = fetch_full_description(video_id)
            except YouTubeSearchError as exc:
                return self._send_json({"error": str(exc)}, status=502)
            except Exception as exc:  # noqa: BLE001 — never drop the connection
                return self._send_json({"error": f"description error: {exc}"}, status=502)
            return self._send_json({"description": description})

        def _api_trends(self, parsed):
            qs = urllib.parse.parse_qs(parsed.query)
            geo = (qs.get("geo") or [""])[0]
            category = (qs.get("category") or [""])[0]
            refresh = (qs.get("refresh") or [""])[0].strip().lower() in ("1", "true", "yes", "on")
            # get_trends() never raises for invalid input: an unknown
            # location falls back to "US" and an unknown category to "All".
            # It only raises when the upstream call itself failed, which is
            # answered with 502 (like /api/youtube) so the UI can tell
            # "no trends" from "Google is down". A busy server (we refused
            # to queue more upstream requests) is 503 + Retry-After.
            try:
                payload = get_trends(geo=geo, category=category, refresh=refresh)
            except TrendsBusy as exc:
                return self._send_json(
                    {"error": f"Trends server is busy, please retry in a moment: {exc}"},
                    status=503,
                    headers={"Retry-After": "5"},
                )
            except TrendsError as exc:
                return self._send_json({"error": f"Trends unavailable: {exc}"}, status=502)
            except Exception as exc:  # noqa: BLE001 — never drop the connection
                return self._send_json({"error": f"Trends error: {exc}"}, status=502)
            return self._send_json(payload)

        def _api_summary(self, parsed):
            # The summary has two halves that fail independently: the
            # transcript fetch and the summarizer provider. Every state
            # gets its own answer, so "this video has no transcript" is
            # never mixed up with "the fetch is broken" or "the
            # summarizer is not configured".
            qs = urllib.parse.parse_qs(parsed.query)
            video_id = (qs.get("v") or [""])[0].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
                return self._send_json(
                    {"state": "invalid_request",
                     "message": "missing or invalid video id"},
                    status=400,
                )
            try:
                payload = get_summary(video_id)
            except SummarizerError as exc:
                return self._send_json(exc.payload(), status=exc.status)
            except TranscriptError as exc:
                return self._send_json(
                    {"state": exc.state, "message": exc.message},
                    status=exc.status,
                )
            except Exception:  # noqa: BLE001 — never drop the connection
                return self._send_json(
                    {"state": "fetch_broken",
                     "message": "The summary could not be produced."},
                    status=502,
                )
            return self._send_json(payload)

        def _api_version(self, parsed):
            # The client compares this with the build id it was loaded with.
            # The answer must never come from a cache.
            return self._send_json(
                {"build": build_id()},
                headers={"Cache-Control": "no-store"},
            )

        # ---------------------------------------------------------- settings

        def _settings_payload(self):
            """Current summarizer settings. The API key is never echoed.

            Only the resolved non-secret fields and whether a key is set
            are returned; environment overrides are reported so the UI can
            say that a saved value will not win over the environment.
            """
            # The form edits the config files, so it shows what is saved
            # there - not the environment value that currently overrides
            # it. Whether the summary is actually configured is decided by
            # the resolved config (env first), reported separately.
            file_config = load_file_config()
            effective = load_config()
            env_overrides = [
                key for env_name, key in (
                    (ENV_BASE_URL, "base_url"),
                    (ENV_MODEL, "model"),
                    (ENV_API_KEY, "api_key"),
                    (ENV_MAX_TRANSCRIPT_CHARS, "max_transcript_chars"),
                ) if (os.environ.get(env_name) or "").strip()
            ]
            return {
                "base_url": file_config.get("base_url") or "",
                "model": file_config.get("model") or "",
                "max_transcript_chars": file_config.get("max_transcript_chars"),
                "api_key_set": bool(effective.get("api_key")),
                "api_key_in_file": bool(file_config.get("api_key")),
                "api_key_from_env": "api_key" in env_overrides,
                "env_overrides": env_overrides,
                "missing": missing_parts(effective),
                "config_file": config_file_path(),
            }

        def _api_settings_get(self):
            return self._send_json(
                self._settings_payload(),
                headers={"Cache-Control": "no-store"},
            )

        def _api_settings_save(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 65536:
                return self._send_json({"error": "invalid request body"}, status=400)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return self._send_json({"error": "invalid JSON"}, status=400)
            if not isinstance(body, dict):
                return self._send_json({"error": "invalid JSON"}, status=400)

            base_url = str(body.get("base_url") or "").strip()
            if base_url and not re.match(r"^https?://", base_url, re.IGNORECASE):
                return self._send_json(
                    {"error": "Base URL must start with http:// or https://",
                     "field": "base_url"},
                    status=400,
                )
            max_chars = body.get("max_transcript_chars")
            if max_chars not in (None, ""):
                try:
                    number = int(str(max_chars).strip())
                except (TypeError, ValueError):
                    number = 0
                if number <= 0:
                    return self._send_json(
                        {"error": "Max transcript characters must be a positive whole number.",
                         "field": "max_transcript_chars"},
                        status=400,
                    )
                max_chars = number
            else:
                max_chars = None

            values = {
                "base_url": base_url,
                "model": str(body.get("model") or "").strip(),
                "api_key": str(body.get("api_key") or "").strip(),
                "max_transcript_chars": max_chars,
            }
            try:
                saved_path = save_config(values)
            except OSError as exc:
                return self._send_json(
                    {"error": f"Could not write the config file: {exc}"},
                    status=500,
                )
            clear_summary_cache()  # new settings must not serve old summaries
            payload = self._settings_payload()
            payload["saved"] = True
            payload["config_file"] = saved_path
            return self._send_json(payload, headers={"Cache-Control": "no-store"})

        def _send_json(self, payload, status=200, headers=None):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":  # a HEAD reply carries no body
                self.wfile.write(body)

        def guess_type(self, path):  # ensure .js/.css/.html types on Windows
            ctype, _ = mimetypes.guess_type(path)
            return ctype or "application/octet-stream"

        # ------------------------------------------------------------ index

        def _send_index(self, head_only=False):
            """Serve the HTML with versioned asset urls and a build stamp.

            The asset urls carry the build id, so a new build is a new url:
            the browser can never run an old app.js against new markup.
            """
            path = os.path.join(STATIC_DIR, "index.html")
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
                mtime = os.stat(path).st_mtime
            except OSError:
                self.send_error(404, "File not found")
                return

            build = build_id()
            text = raw.decode("utf-8")
            text = text.replace('href="style.css"', 'href="style.css?v=%s"' % build)
            text = text.replace('src="app.js"', 'src="app.js?v=%s"' % build)
            text = text.replace(BUILD_ID_PLACEHOLDER, build)
            body = text.encode("utf-8")

            etag = '"%s"' % hashlib.sha256(body).hexdigest()[:20]
            last_modified = self.date_time_string(mtime)
            if self._is_not_modified(etag, mtime):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Last-Modified", last_modified)
                self.end_headers()
                return

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", last_modified)
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _is_not_modified(self, etag, mtime):
            """Conditional request handling (RFC 7232)."""
            if_none_match = self.headers.get("If-None-Match")
            if if_none_match:
                tags = [tag.strip() for tag in if_none_match.split(",")]
                return "*" in tags or etag in tags
            if_modified_since = self.headers.get("If-Modified-Since")
            if if_modified_since:
                try:
                    since = parsedate_to_datetime(if_modified_since)
                except (TypeError, ValueError):
                    return False
                if since.tzinfo is None:
                    since = since.replace(tzinfo=datetime.timezone.utc)
                last = datetime.datetime.fromtimestamp(int(mtime), datetime.timezone.utc)
                return last <= since
            return False

    return Handler


def create_server(host="127.0.0.1", port=8000) -> ThreadingHTTPServer:
    """A threaded server for the UI; port 0 asks the OS for a free port."""
    return ThreadingHTTPServer((host, port), make_handler())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Search and browse YouTube titles.")
    parser.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    args = parser.parse_args(argv)

    server = create_server(args.host, args.port)
    print(f"YouTube Title Browser at http://{args.host}:{server.server_address[1]}  (Ctrl+C to stop)")
    print(f"build {build_id()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
