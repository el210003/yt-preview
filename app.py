#!/usr/bin/env python3
"""YouTube Title Browser — entry point.

Serves a local web UI that searches YouTube live (public results pages,
no API key) and lets you browse, preview and open videos.

Usage:
    python app.py [--port 8000] [--host 127.0.0.1]
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from ytb.trends import fetch_trends
from ytb.youtube_search import YouTubeSearchError, fetch_full_description, search_youtube

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


def make_handler():
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=STATIC_DIR, **kwargs)

        def log_message(self, fmt, *args):  # quieter logs
            pass

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/api/youtube":
                return self._api_youtube(parsed)
            if parsed.path == "/api/description":
                return self._api_description(parsed)
            if parsed.path == "/api/trends":
                return self._api_trends(parsed)
            return super().do_GET()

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
            geo = (qs.get("geo") or ["US"])[0].strip() or "US"
            # fetch_trends() never raises; it logs and returns [] on errors
            # so the response shape stays {"trends": [...]} like /api/youtube.
            trends = fetch_trends(geo=geo)
            return self._send_json({"trends": trends})

        def _send_json(self, payload, status=200):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def guess_type(self, path):  # ensure .js/.css/.html types on Windows
            ctype, _ = mimetypes.guess_type(path)
            return ctype or "application/octet-stream"

    return Handler


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Search and browse YouTube titles.")
    parser.add_argument("--port", type=int, default=8000, help="Port (default: 8000)")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.host, args.port), make_handler())
    print(f"YouTube Title Browser at http://{args.host}:{args.port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())