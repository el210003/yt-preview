"""Tests for ytb.trends — no network access, the HTTP layer is stubbed."""

import os
import re
import unittest
import urllib.error
from unittest import mock

from ytb import trends
from ytb.trends import (
    MAX_CACHE_ENTRIES,
    STATIC_CATEGORIES,
    SUPPORTED_GEOS,
    TrendsError,
)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "trends_page.html")

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0">
  <channel>
    <title>Daily Search Trends</title>
    <item>
      <title>alpha trend</title>
      <ht:approx_traffic>500K+</ht:approx_traffic>
      <link>https://trends.google.com/trending/rss?geo=US</link>
      <ht:news_item>
        <ht:news_item_title>Alpha</ht:news_item_title>
        <ht:news_item_url>https://news.example.com/alpha</ht:news_item_url>
      </ht:news_item>
    </item>
    <item>
      <title>beta trend</title>
      <link>https://trends.google.com/trending/rss?geo=US</link>
    </item>
    <item>
      <ht:approx_traffic>10+</ht:approx_traffic>
    </item>
  </channel>
</rss>
"""

EMPTY_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0">
  <channel><title>Daily Search Trends</title></channel>
</rss>
"""


class FakeHTTP:
    """Stand-in for ytb.trends._http_get that records every request."""

    def __init__(self, rss=RSS, page=None, rss_error=None, page_error=None):
        self.rss = rss
        self.page = page
        self.rss_error = rss_error
        self.page_error = page_error
        self.calls = []

    def __call__(self, url, timeout, accept=None):
        self.calls.append(url)
        if "/trending/rss" in url:
            if self.rss_error:
                raise self.rss_error
            return self.rss
        if "trends.google.com/trending?" in url:
            if self.page_error:
                raise self.page_error
            if self.page is None:
                raise AssertionError(f"unexpected page request: {url}")
            return self.page
        raise AssertionError(f"unexpected request: {url}")

    @property
    def rss_calls(self):
        return [c for c in self.calls if "/trending/rss" in c]

    @property
    def page_calls(self):
        return [c for c in self.calls if "trending?" in c]


def load_fixture():
    with open(FIXTURE, encoding="utf-8") as fh:
        return fh.read()


class TrendsTestBase(unittest.TestCase):
    def setUp(self):
        trends.clear_cache()
        self.addCleanup(trends.clear_cache)


class TestFeedParsing(TrendsTestBase):
    def test_reads_namespaced_traffic_and_news_url(self):
        items = trends._parse_feed(RSS)
        self.assertEqual(len(items), 2)  # the third item has no title
        first = items[0]
        self.assertEqual(first["keyword"], "alpha trend")
        self.assertEqual(first["traffic"], "500K+")
        self.assertEqual(first["link"], "https://news.example.com/alpha")

    def test_missing_fields_fall_back(self):
        items = trends._parse_feed(RSS)
        second = items[1]
        self.assertEqual(second["keyword"], "beta trend")
        self.assertEqual(second["traffic"], "")
        # no ht:news_item_url -> the item <link> is used
        self.assertEqual(second["link"], "https://trends.google.com/trending/rss?geo=US")

    def test_item_without_title_is_skipped(self):
        items = trends._parse_feed(RSS)
        self.assertNotIn("beta trend", [i["keyword"] for i in items][2:])

    def test_malformed_xml_returns_empty_list(self):
        self.assertEqual(trends._parse_feed("<rss><channel><item>"), [])
        self.assertEqual(trends._parse_feed("not xml at all"), [])

    def test_empty_feed_is_not_an_error(self):
        fake = FakeHTTP(rss=EMPTY_RSS)
        with mock.patch.object(trends, "_http_get", fake):
            self.assertEqual(trends.fetch_trends("US"), [])


class TestGeoValidation(TrendsTestBase):
    def test_valid_codes_are_normalised(self):
        self.assertEqual(trends._normalize_geo("us"), "US")
        self.assertEqual(trends._normalize_geo(" tw "), "TW")
        self.assertEqual(trends._normalize_geo("GB"), "GB")

    def test_unknown_and_garbage_codes_are_rejected(self):
        for value in ("ZZZZ", "US!", "a" * 20, "../etc/passwd", "", "  ", "U S"):
            with self.subTest(value=value):
                self.assertEqual(trends._normalize_geo(value), "")

    def test_invalid_geo_falls_back_to_the_default(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="ZZZZ", category="All")
        self.assertEqual(payload["geo"], "US")
        self.assertIn("geo=US", fake.rss_calls[0])
        self.assertNotIn("ZZZZ", fake.rss_calls[0])

    def test_unknown_geo_never_reaches_the_network(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            trends.get_trends(geo="ABCD1234", category="All")
        for url in fake.calls:
            self.assertNotIn("ABCD1234", url)


class TestCategoryValidation(TrendsTestBase):
    def test_unknown_category_falls_back_to_all(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="US", category="<script>alert(1)</script>")
        self.assertEqual(payload["category"], "All")
        self.assertEqual(payload["source"], "rss")
        self.assertTrue(payload["trends"])
        # the general list is served, the category page is not even requested
        self.assertEqual(fake.page_calls, [])

    def test_known_category_name_is_resolved(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="US", category="technology")
        self.assertEqual(payload["category"], "Technology")
        self.assertEqual(payload["source"], "category")

    def test_ampersand_alias_resolves(self):
        self.assertEqual(
            trends._resolve_category("US", "Business & Finance", {})[0], "Business and Finance"
        )

    def test_numeric_category_is_resolved(self):
        name, cid = trends._resolve_category("US", "18", {})
        self.assertEqual(name, "Technology")
        self.assertEqual(cid, 18)

    def test_unknown_numeric_category_falls_back_to_all(self):
        self.assertEqual(trends._resolve_category("US", "9999", {}), ("All", None))


class TestCacheKeying(TrendsTestBase):
    def test_same_key_hits_the_cache(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            first = trends.fetch_trends("US")
            second = trends.fetch_trends("US")
        self.assertEqual(first, second)
        self.assertEqual(len(fake.rss_calls), 1)

    def test_different_geo_does_not_collide(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            trends.fetch_trends("US")
            trends.fetch_trends("TW")
        self.assertEqual(len(fake.rss_calls), 2)
        self.assertIn("geo=US", fake.rss_calls[0])
        self.assertIn("geo=TW", fake.rss_calls[1])

    def test_different_category_does_not_collide(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            trends.fetch_category_trends("US", "Sports")
            trends.fetch_category_trends("US", "Politics")
        self.assertEqual(len(fake.page_calls), 2)
        self.assertIn("category=17", fake.page_calls[0])
        self.assertIn("category=14", fake.page_calls[1])

    def test_cache_is_bounded(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            for i in range(MAX_CACHE_ENTRIES * 2):
                trends.fetch_trends("US")
                trends.fetch_category_trends("US", f"Category {i}")
        self.assertLessEqual(len(trends._cache), MAX_CACHE_ENTRIES)


class TestFailureHandling(TrendsTestBase):
    def test_upstream_failure_raises_a_typed_error(self):
        fake = FakeHTTP(rss_error=urllib.error.URLError("boom"))
        with mock.patch.object(trends, "_http_get", fake):
            with self.assertRaises(TrendsError):
                trends.fetch_trends("US")

    def test_failure_is_not_cached_as_an_empty_list(self):
        fake = FakeHTTP(rss_error=urllib.error.URLError("boom"))
        with mock.patch.object(trends, "_http_get", fake):
            with self.assertRaises(TrendsError):
                trends.fetch_trends("US")
            entry = trends._cache.get(("us", "all"))
            self.assertIsNotNone(entry)
            self.assertIsNone(entry.items)  # an error, not an empty result
            self.assertIsNotNone(entry.error)

    def test_failure_is_negatively_cached(self):
        fake = FakeHTTP(rss_error=urllib.error.URLError("boom"))
        with mock.patch.object(trends, "_http_get", fake):
            with self.assertRaises(TrendsError):
                trends.fetch_trends("US")
            with self.assertRaises(TrendsError):
                trends.fetch_trends("US")
        # the second call failed fast, without a second upstream request
        self.assertEqual(len(fake.rss_calls), 1)

    def test_malformed_feed_is_reported_as_empty_and_not_cached(self):
        fake = FakeHTTP(rss="<rss><channel><item>")
        with mock.patch.object(trends, "_http_get", fake):
            self.assertEqual(trends.fetch_trends("US"), [])
        self.assertIsNone(trends._cache.get(("us", "all")))


class TestCategoryPage(TrendsTestBase):
    def test_parses_rows_and_the_category_menu(self):
        rows, menu = trends._parse_trends_page(load_fixture())
        self.assertTrue(rows)
        self.assertEqual(rows[0]["keyword"], "cloud gaming")
        self.assertEqual(rows[0]["traffic"], "500+")
        self.assertIn(18, rows[0]["categories"])
        self.assertEqual(menu.get("Technology"), 18)
        self.assertEqual(menu.get("Sports"), 17)
        self.assertEqual(menu.get("Climate"), 20)

    def test_category_rows_are_filtered_by_id(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            items, source = trends.fetch_category_trends("US", "Sports")
        self.assertEqual(source, "category")
        self.assertTrue(items)
        self.assertTrue(all("keyword" in i and "traffic" in i and "link" in i for i in items))
        self.assertEqual(items[0]["keyword"], "spurs vs celtics")
        for item in items:
            self.assertTrue(item["link"].startswith("http"))

    def test_falls_back_to_the_general_list_when_the_page_fails(self):
        fake = FakeHTTP(page=load_fixture(), page_error=urllib.error.URLError("boom"))
        with mock.patch.object(trends, "_http_get", fake):
            items, source = trends.fetch_category_trends("US", "Technology")
        self.assertEqual(source, "fallback")
        self.assertTrue(items)  # the general list is intact
        self.assertIn("alpha trend", [i["keyword"] for i in items])

    def test_falls_back_when_the_category_has_no_rows(self):
        # "Health" has no row in the fixture
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            items, source = trends.fetch_category_trends("US", "Health")
        self.assertEqual(source, "fallback")
        self.assertTrue(items)

    def test_unreadable_page_falls_back(self):
        fake = FakeHTTP(page="<html><body>no payload here</body></html>")
        with mock.patch.object(trends, "_http_get", fake):
            items, source = trends.fetch_category_trends("US", "Sports")
        self.assertEqual(source, "fallback")
        self.assertTrue(items)


class TestApiPayload(TrendsTestBase):
    def test_payload_shape(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="US", category="All")
        for key in ("trends", "geo", "category", "source", "categoryUnavailable"):
            self.assertIn(key, payload)
        self.assertIsInstance(payload["trends"], list)
        self.assertEqual(payload["source"], "rss")

    def test_invalid_input_never_raises(self):
        fake = FakeHTTP(page=load_fixture())
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="!!!", category="<b>nope</b>")
        self.assertEqual(payload["geo"], "US")
        self.assertEqual(payload["category"], "All")
        self.assertIn("trends", payload)

    def test_links_are_never_the_shared_feed_url(self):
        fake = FakeHTTP()
        with mock.patch.object(trends, "_http_get", fake):
            payload = trends.get_trends(geo="US", category="All")
        for item in payload["trends"]:
            self.assertNotIn("/trending/rss", item["link"])
            self.assertTrue(item["link"].startswith("http"))


class TestUiContract(TrendsTestBase):
    """The UI lists and the server allow-list must not drift apart."""

    @staticmethod
    def read_static(name):
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", name
        )
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_geo_options_match_the_server_allow_list(self):
        html = self.read_static("index.html")
        select = re.search(r'<select id="trends-geo".*?</select>', html, re.DOTALL)
        self.assertIsNotNone(select)
        options = re.findall(r'<option value="([^"]+)"', select.group(0))
        self.assertEqual(sorted(options), sorted(SUPPORTED_GEOS))

    def test_category_options_match_the_server_mapping(self):
        html = self.read_static("index.html")
        select = re.search(r'<select id="trends-category".*?</select>', html, re.DOTALL)
        self.assertIsNotNone(select)
        options = re.findall(r'<option value="([^"]+)"', select.group(0))
        self.assertEqual(options[0], "All")
        self.assertEqual(sorted(options[1:]), sorted(STATIC_CATEGORIES))


if __name__ == "__main__":
    unittest.main()
