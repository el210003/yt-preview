"""Tests for the static file delivery - cache policy, build id, stale clients.

Issue #3 ("when pressing the trending button, nothing happened") was a stale
client problem: the browser was allowed to keep an old app.js and ran it
against new markup. The server now revalidates every static file, versions
the asset urls with a build id and reports that build id at runtime.
"""

import json
import os
import re
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

from ytb import trends

STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)

EXPECTED_CACHE_CONTROL = "no-cache, must-revalidate"

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>alpha trend</title>
      <link>https://trends.google.com/trending/rss?geo=US</link>
    </item>
  </channel>
</rss>
"""


def fake_get(url, timeout, accept=None):
    """Minimal stand-in for ytb.trends._http_get."""
    if "/trending/rss" in url:
        return RSS
    return "<html><body>no categories here</body></html>"


class StaticServerTestBase(unittest.TestCase):
    """Starts the real application on a random local port."""

    def serve(self):
        import app

        server = ThreadingHTTPServer(("127.0.0.1", 0), app.make_handler())
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def get(self, port, path, headers=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}", headers=headers or {}
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()


class TestCachePolicy(StaticServerTestBase):
    """Static files must never be served from a stale browser cache.

    The assets (app.js, style.css) are served by SimpleHTTPRequestHandler:
    they carry a Last-Modified and the server honours If-Modified-Since for
    them, but it sends no ETag and ignores If-None-Match - see
    test_if_none_match_is_ignored_for_assets. The HTML is served by the
    application itself and honours If-None-Match and If-Modified-Since.
    """

    def test_index_html_is_not_cached_stale(self):
        port = self.serve()
        status, headers, _ = self.get(port, "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)

    def test_app_js_is_not_cached_stale(self):
        port = self.serve()
        status, headers, _ = self.get(port, "/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)

    def test_style_css_is_not_cached_stale(self):
        port = self.serve()
        status, headers, _ = self.get(port, "/style.css")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)

    def test_conditional_request_answers_304_with_the_cache_header(self):
        # "no-cache, must-revalidate" means the browser revalidates on every
        # load - the server has to answer 304 for an unchanged file, and the
        # cache header has to be on that answer as well.
        port = self.serve()
        status, headers, _ = self.get(port, "/app.js")
        self.assertEqual(status, 200)
        last_modified = headers.get("Last-Modified")
        self.assertTrue(last_modified, "the server must send Last-Modified")

        status, headers, body = self.get(
            port, "/app.js", {"If-Modified-Since": last_modified}
        )
        self.assertEqual(status, 304)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)
        self.assertEqual(body, b"")

    def test_conditional_request_on_the_html_answers_304(self):
        port = self.serve()
        status, headers, _ = self.get(port, "/")
        self.assertEqual(status, 200)
        last_modified = headers.get("Last-Modified")
        self.assertTrue(last_modified)

        status, headers, body = self.get(
            port, "/", {"If-Modified-Since": last_modified}
        )
        self.assertEqual(status, 304)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)
        self.assertEqual(body, b"")

    def test_conditional_request_with_the_etag_answers_304_for_the_html(self):
        # Only the HTML carries an ETag - the assets do not, see
        # test_if_none_match_is_ignored_for_assets.
        port = self.serve()
        status, headers, _ = self.get(port, "/")
        self.assertEqual(status, 200)
        etag = headers.get("ETag")
        self.assertTrue(etag, "the html must carry an ETag")

        status, headers, _ = self.get(port, "/", {"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)

    def test_a_changed_file_is_sent_again(self):
        # The server honours If-Modified-Since for assets: an unchanged file
        # is answered with 304, a changed file with 200 and the new content.
        # The file is changed in a copy of the static directory, so the
        # repository is never touched and the copy disappears with the
        # temporary directory.
        import app

        with tempfile.TemporaryDirectory() as tmp:
            static = os.path.join(tmp, "static")
            shutil.copytree(STATIC_DIR, static)
            with mock.patch.object(app, "STATIC_DIR", static):
                port = self.serve()
                status, headers, body = self.get(port, "/app.js")
                self.assertEqual(status, 200)
                last_modified = headers.get("Last-Modified")
                self.assertTrue(last_modified, "the server must send Last-Modified")

                # unchanged -> 304, nothing is sent again
                status, headers, body = self.get(
                    port, "/app.js", {"If-Modified-Since": last_modified}
                )
                self.assertEqual(status, 304)
                self.assertEqual(body, b"")

                # changed -> 200 with the new content
                path = os.path.join(static, "app.js")
                old_mtime = os.path.getmtime(path)
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write("\n// changed by the test\n")
                # the mtime has to be strictly newer than the Last-Modified
                # the server sent, otherwise the answer would still be 304
                os.utime(path, (old_mtime + 2, old_mtime + 2))

                status, headers, body = self.get(
                    port, "/app.js", {"If-Modified-Since": last_modified}
                )
                self.assertEqual(status, 200)
                self.assertIn(b"changed by the test", body)
                self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)

    def test_if_none_match_is_ignored_for_assets(self):
        # Documents the asymmetry between the assets and the HTML: the
        # assets are served by SimpleHTTPRequestHandler, which sends no ETag
        # and ignores If-None-Match - the file is sent again. Only the HTML
        # (served by the application) answers 304 for an If-None-Match.
        port = self.serve()
        status, headers, body = self.get(port, "/app.js")
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("ETag"), "the assets carry no ETag")

        status, headers, body = self.get(
            port, "/app.js", {"If-None-Match": '"whatever"'}
        )
        self.assertEqual(status, 200)
        self.assertTrue(body, "the asset is sent again")
        self.assertEqual(headers.get("Cache-Control"), EXPECTED_CACHE_CONTROL)


class TestApiPolicy(StaticServerTestBase):
    """The JSON API keeps its own behaviour."""

    def test_the_version_endpoint_is_never_cached(self):
        port = self.serve()
        status, headers, body = self.get(port, "/api/version")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn("build", json.loads(body.decode("utf-8")))

    def test_the_trends_endpoint_keeps_its_own_headers(self):
        port = self.serve()
        with mock.patch.object(trends, "_http_get", fake_get):
            status, headers, _ = self.get(port, "/api/trends?geo=US&category=All")
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Cache-Control"))
        self.assertIsNone(headers.get("Retry-After"))


class TestBuildId(StaticServerTestBase):
    """The build id tells a current client from a stale one."""

    def test_the_html_references_the_assets_with_the_build_id(self):
        import app

        port = self.serve()
        status, _, body = self.get(port, "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        build = app.build_id()
        self.assertIn(f'app.js?v={build}', html)
        self.assertIn(f'style.css?v={build}', html)
        # the placeholder never reaches the browser
        self.assertNotIn(app.BUILD_ID_PLACEHOLDER, html)

    def test_the_html_carries_the_build_id_as_a_meta_tag(self):
        import app

        port = self.serve()
        status, _, body = self.get(port, "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        match = re.search(r'<meta name="app-build" content="([^"]+)"', html)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), app.build_id())

    def test_the_version_endpoint_reports_the_build_of_the_served_html(self):
        import app

        port = self.serve()
        _, _, body = self.get(port, "/api/version")
        server_build = json.loads(body.decode("utf-8"))["build"]
        self.assertEqual(server_build, app.build_id())

        _, _, html_body = self.get(port, "/")
        html = html_body.decode("utf-8")
        self.assertIn(f'app.js?v={server_build}', html)

    def test_the_build_id_changes_when_an_asset_changes(self):
        import app

        with tempfile.TemporaryDirectory() as tmp:
            for name in app.BUILD_ASSETS:
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as fh:
                    fh.write("first version\n")
            with mock.patch.object(app, "STATIC_DIR", tmp):
                first = app.build_id()
                # unchanged assets keep the same id
                self.assertEqual(first, app.build_id())
                with open(os.path.join(tmp, "app.js"), "a", encoding="utf-8") as fh:
                    fh.write("second version\n")
                second = app.build_id()
        self.assertNotEqual(first, second)

    def test_the_build_id_is_not_a_constant(self):
        import app

        self.assertNotEqual(app.build_id(), "dev")
        self.assertRegex(app.build_id(), r"^[0-9a-f]{12}$")


class TestClientSourceSmokeChecks(unittest.TestCase):
    """Source level smoke checks for the client.

    These tests assert that certain constructs are still present in the
    source of static/app.js and static/index.html - they do NOT prove that
    the client behaves in a given way. The behaviour of the client (the
    dropdown fallback, the guarded click handler, the client-vs-server build
    comparison) is verified by the browser observations listed in the
    description of PR #4, not by this suite.
    """

    @staticmethod
    def read_static(name):
        with open(os.path.join(STATIC_DIR, name), encoding="utf-8") as fh:
            return fh.read()

    def test_the_source_contains_the_dropdown_fallback(self):
        # Source check: trendsContainer() mentions the panel first and the
        # dropdown second, so the dropdown is the fallback for markup without
        # a panel.
        script = self.read_static("app.js")
        match = re.search(r"function trendsContainer\(\) \{(.*?)\n\}", script, re.DOTALL)
        self.assertIsNotNone(match)
        body = match.group(1)
        self.assertIn("els.trendsPanel", body)
        self.assertIn("els.trendsDropdown", body)
        # the panel is the normal case, the dropdown the fallback
        self.assertLess(
            body.index("els.trendsPanel"), body.index("els.trendsDropdown")
        )

    def test_the_source_contains_the_trending_failure_message(self):
        # Source check: the client has a showTrendsError() helper and the
        # message it uses when the click handler fails.
        script = self.read_static("app.js")
        self.assertIn("showTrendsError", script)
        self.assertIn("Trending failed", script)

    def test_the_source_contains_the_build_comparison(self):
        # Source check: the client reads the server build at runtime and has
        # a message for the case that the two builds differ.
        script = self.read_static("app.js")
        self.assertIn("/api/version", script)
        self.assertIn("CLIENT_BUILD", script)
        self.assertIn("Client out of date", script)

    def test_the_html_source_contains_the_build_placeholder(self):
        # Source check: the server replaces this placeholder with the build
        # id when it serves the HTML.
        html = self.read_static("index.html")
        self.assertIn('name="app-build"', html)
        self.assertIn("__BUILD_ID__", html)

    def test_the_source_encodes_the_video_id_of_the_summary_query(self):
        # Source check: the video id is put into the query url, so it has
        # to be encoded.
        script = self.read_static("app.js")
        self.assertIn("encodeURIComponent(vid)", script)

    def test_every_summary_state_has_a_message_in_the_client(self):
        # Source check: every state the server can answer has its own text
        # in the client, so no state is shown as a generic failure.
        script = self.read_static("app.js")
        match = re.search(r"const SUMMARY_ERROR_MESSAGES = \{(.*?)\n\}",
                          script, re.DOTALL)
        self.assertIsNotNone(match)
        body = match.group(1)
        for state in ("invalid_request", "no_transcript", "video_unavailable",
                      "fetch_broken", "network_error", "not_configured",
                      "llm_timeout", "llm_upstream_error", "llm_empty",
                      "llm_bad_response", "timeout"):
            self.assertIn(f"{state}:", body, state)


if __name__ == "__main__":
    unittest.main()
