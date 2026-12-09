"""Tests for the Takeout loaders and search index."""

import json
import os
import tempfile
import unittest

from ytb.loaders import (
    SearchesLoader,
    SubscriptionsLoader,
    UploadsLoader,
    WatchHistoryLoader,
    load_takeout,
)
from ytb.search import VideoIndex


class LoaderTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def write_json(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path


class TestWatchHistoryLoader(LoaderTestBase):
    def test_parses_entries(self):
        path = self.write_json("videos-watch-history.json", [
            {
                "header": "YouTube and YouTube Music/history/videoid",
                "title": "Big Buck Bunny",
                "titleUrl": "https://www.youtube.com/watch?v=aqz-KE-bpKQ",
                "descriptionText": "The awesome open source movie",
                "subtitle": [{"name": "Blender", "url": "http://www.youtube.com/@blender"}],
                "time": "2023-04-01 12:30:00 UTC",
            },
            {"title": "No URL entry"},
        ])
        items = WatchHistoryLoader().load(path)
        self.assertEqual(len(items), 2)
        first = items[0]
        self.assertEqual(first.title, "Big Buck Bunny")
        self.assertEqual(first.channel, "Blender")
        self.assertEqual(first.date, "2023-04-01")
        self.assertEqual(first.source, "watch-history")

    def test_ndjson(self):
        path = os.path.join(self.dir, "videos-watch-history.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{"title": "A", "titleUrl": "u1"}\n{"title": "B"}\n')
        items = WatchHistoryLoader().load(path)
        self.assertEqual([i.title for i in items], ["A", "B"])


class TestSearchesLoader(LoaderTestBase):
    def test_parses_queries(self):
        path = self.write_json("videos-searches.json", [
            {"title": "python tutorial", "titleUrl": "https://www.youtube.com/results?search_query=python",
             "time": "2024-01-02 08:00:00 UTC"},
        ])
        items = SearchesLoader().load(path)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "python tutorial")
        self.assertEqual(items[0].date, "2024-01-02")


class TestUploadsLoader(LoaderTestBase):
    def test_parses_uploads_dir(self):
        os.makedirs(os.path.join(self.dir, "my_uploads"))
        self.write_json("my_uploads/uploads_0.json", [
            {
                "Title": "My video",
                "Video ID": "abc123",
                "Description": "desc here",
                "Publication date": "2022-11-05",
                "Thumbnail": "https://i.ytimg.com/vi/abc123/hqdefault.jpg",
            },
        ])
        items = UploadsLoader().load(os.path.join(self.dir, "my_uploads"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].url, "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(items[0].thumbnail, "https://i.ytimg.com/vi/abc123/hqdefault.jpg")
        self.assertEqual(items[0].date, "2022-11-05")


class TestSubscriptionsLoader(LoaderTestBase):
    def test_parses_csv(self):
        path = os.path.join(self.dir, "subscriptions.csv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("channel ID,channel URL,channel name,channel description\n")
            fh.write("UC123,https://www.youtube.com/channel/UC123,Some Channel,A channel\n")
        items = SubscriptionsLoader().load(path)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Some Channel")
        self.assertEqual(items[0].source, "subscriptions")


class TestLoadTakeout(LoaderTestBase):
    def test_full_layout(self):
        self.write_json("videos-watch-history.json", [{"title": "T1", "titleUrl": "u"}])
        self.write_json("videos-searches.json", [{"title": "q1"}])
        items = load_takeout(self.dir)
        titles = {i.title for i in items}
        self.assertIn("T1", titles)
        self.assertIn("q1", titles)


class TestSearchIndex(unittest.TestCase):
    def make_index(self):
        from ytb.model import VideoItem
        return VideoIndex([
            VideoItem(title="Python tutorial for beginners", channel="CodeAcademy",
                      date="2023-01-01", snippet="learn python"),
            VideoItem(title="Cooking pasta", channel="FoodTV",
                      date="2024-05-05", snippet="italian food"),
            VideoItem(title="Python advanced typing", channel="CodeAcademy",
                      date="2022-02-02", snippet="typing"),
        ])

    def test_full_text(self):
        idx = self.make_index()
        results = idx.search(query="python typing")
        self.assertEqual([r.title for r in results], ["Python advanced typing"])

    def test_channel_filter(self):
        idx = self.make_index()
        results = idx.search(channel="FoodTV")
        self.assertEqual(len(results), 1)

    def test_date_range(self):
        idx = self.make_index()
        results = idx.search(date_from="2023-01-01", date_to="2023-12-31")
        self.assertEqual([r.title for r in results], ["Python tutorial for beginners"])

    def test_no_query_returns_all(self):
        idx = self.make_index()
        self.assertEqual(len(idx.search()), 3)

    def test_sort_newest_oldest(self):
        idx = self.make_index()
        newest = idx.search(sort="newest")
        self.assertEqual(newest[0].title, "Cooking pasta")
        oldest = idx.search(sort="oldest")
        self.assertEqual(oldest[0].title, "Python advanced typing")

    def test_sort_with_query(self):
        idx = self.make_index()
        results = idx.search(query="python", sort="oldest")
        self.assertEqual([r.title for r in results],
                         ["Python advanced typing", "Python tutorial for beginners"])


if __name__ == "__main__":
    unittest.main()