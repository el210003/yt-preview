"""Takeout parsers.

Each loader implements ``load(path) -> list[VideoItem]`` and is tolerant of
missing/renamed files so a partial Takeout export still works.
"""

from __future__ import annotations

import csv
import json
import os
from typing import Iterable

from .model import VideoItem


# --------------------------------------------------------------------------- helpers

def _read_json(path: str):
    """Read a JSON file that may be a JSON array or NDJSON (one object/line)."""
    with open(path, "r", encoding="utf-8-sig") as fh:
        text = fh.read().strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        items = []
        for line in text.splitlines():
            line = line.strip().rstrip(",")
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return items


def _normalize_date(value) -> str:
    """Normalize Takeout dates like '2023-04-01 12:30:00 UTC' to YYYY-MM-DD."""
    if not value:
        return ""
    text = str(value).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S %Z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
        try:
            from datetime import datetime
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    # Fall back to the first 10 characters if they look like a date.
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return ""


def _get(d: dict, *keys, default=""):
    """Case-insensitive key lookup across several candidate key names."""
    lowered = {str(k).lower(): v for k, v in d.items()}
    for key in keys:
        if key.lower() in lowered:
            return lowered[key.lower()]
    return default


# --------------------------------------------------------------------------- loaders

class WatchHistoryLoader:
    """Parses ``videos-watch-history.json`` (Takeout, JSON format)."""

    name = "watch-history"

    def load(self, path: str) -> list[VideoItem]:
        data = _read_json(path)
        items: list[VideoItem] = []
        if isinstance(data, dict):
            data = data.get("items", [])
        for entry in data:
            if not isinstance(entry, dict):
                continue
            title = str(_get(entry, "title", default="") or "").strip()
            url = str(_get(entry, "titleUrl", "url", default="") or "").strip()
            if not title and not url:
                continue
            channel = ""
            subtitle = _get(entry, "subtitle", default=None)
            if isinstance(subtitle, list) and subtitle:
                first = subtitle[0]
                if isinstance(first, dict):
                    channel = str(first.get("name", "") or "")
            snippet = str(_get(entry, "descriptionText", "description", default="") or "")
            date = _normalize_date(_get(entry, "time", "publishedDateTime", default=""))
            items.append(VideoItem(
                title=title or url,
                url=url,
                channel=channel,
                date=date,
                snippet=snippet,
                source=self.name,
            ))
        return items


class SearchesLoader:
    """Parses ``videos-searches.json`` — your YouTube search queries."""

    name = "searches"

    def load(self, path: str) -> list[VideoItem]:
        data = _read_json(path)
        items: list[VideoItem] = []
        if isinstance(data, dict):
            data = data.get("items", [])
        for entry in data:
            if not isinstance(entry, dict):
                continue
            title = str(_get(entry, "title", default="") or "").strip()
            if not title:
                continue
            url = str(_get(entry, "titleUrl", "url", default="") or "")
            date = _normalize_date(_get(entry, "time", default=""))
            items.append(VideoItem(
                title=title,
                url=url,
                date=date,
                snippet="Search query",
                source=self.name,
            ))
        return items


class UploadsLoader:
    """Parses every JSON file inside ``my_uploads/``."""

    name = "uploads"

    def load(self, path: str) -> list[VideoItem]:
        items: list[VideoItem] = []
        if os.path.isfile(path):
            files = [path]
        else:
            files = [
                os.path.join(path, fn)
                for fn in sorted(os.listdir(path))
                if fn.lower().endswith(".json")
            ]
        for file in files:
            data = _read_json(file)
            if isinstance(data, dict):
                data = data.get("items", [])
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                title = str(_get(entry, "title", default="") or "").strip()
                video_id = str(_get(entry, "video id", "videoid", default="") or "").strip()
                url = str(_get(entry, "url", default="") or "")
                if not url and video_id:
                    url = f"https://www.youtube.com/watch?v={video_id}"
                if not title and not url:
                    continue
                date = _normalize_date(_get(entry, "publication date", "publish date",
                                             "date", default=""))
                items.append(VideoItem(
                    title=title or url,
                    url=url,
                    channel=str(_get(entry, "channel", default="") or ""),
                    date=date,
                    snippet=str(_get(entry, "description", default="") or ""),
                    thumbnail=str(_get(entry, "thumbnail", default="") or ""),
                    source=self.name,
                ))
        return items


class SubscriptionsLoader:
    """Parses ``subscriptions/subscriptions.csv`` (channel subscriptions)."""

    name = "subscriptions"

    def load(self, path: str) -> list[VideoItem]:
        items: list[VideoItem] = []
        if os.path.isdir(path):
            csvs = [os.path.join(path, fn) for fn in os.listdir(path)
                    if fn.lower().endswith(".csv")]
        else:
            csvs = [path]
        for file in csvs:
            try:
                with open(file, "r", encoding="utf-8-sig", newline="") as fh:
                    for row in csv.DictReader(fh):
                        lowered = {str(k).strip().lower(): (v or "").strip()
                                   for k, v in row.items() if k}
                        channel = lowered.get("channel name") or lowered.get("channel title", "")
                        url = lowered.get("channel url", "")
                        if not channel and not url:
                            continue
                        items.append(VideoItem(
                            title=channel or url,
                            url=url,
                            channel=channel,
                            snippet=lowered.get("channel description", ""),
                            source=self.name,
                        ))
            except (OSError, csv.Error):
                continue
        return items


# --------------------------------------------------------------------------- registry

#: Default loaders tried against the Takeout folder, in priority order.
DEFAULT_LOADERS: list[tuple[str, type]] = [
    ("videos-watch-history.json", WatchHistoryLoader),
    ("videos-searches.json", SearchesLoader),
    ("my_uploads", UploadsLoader),
    ("subscriptions", SubscriptionsLoader),
]


def load_takeout(root: str) -> list[VideoItem]:
    """Load every recognized Takeout collection under *root*.

    *root* may be the Takeout directory itself or the inner
    "Takeout/YouTube and YouTube Music" folder; both are handled.
    """
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Data path is not a directory: {root}")

    # Locate the YouTube folder inside the Takeout archive.
    candidates = [root]
    yt_dir = os.path.join(root, "Takeout", "YouTube and YouTube Music")
    if os.path.isdir(yt_dir):
        candidates.insert(0, yt_dir)

    seen_dirs: set[str] = set()
    items: list[VideoItem] = []
    for base in candidates:
        if base in seen_dirs:
            continue
        seen_dirs.add(base)
        for rel, loader_cls in DEFAULT_LOADERS:
            target = os.path.join(base, rel)
            if not os.path.exists(target):
                continue
            try:
                items.extend(loader_cls().load(target))
            except Exception as exc:  # noqa: BLE001 — keep loading other sources
                print(f"[ytb] warning: failed to load {target}: {exc}")
        if items:
            break
    return items