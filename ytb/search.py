"""In-memory indexing and full-text search over VideoItems."""

from __future__ import annotations

import re
from collections import Counter

from .model import VideoItem

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class VideoIndex:
    """Simple in-memory search index (no external dependencies)."""

    def __init__(self, items: list[VideoItem]):
        self.items = items
        # Precompute lowercase haystacks and token sets for fast filtering.
        self._haystacks: list[str] = []
        self._tokens: list[set[str]] = []
        self._token_docs: Counter = Counter()
        self._by_id: dict[int, int] = {}
        for idx, item in enumerate(items):
            self._by_id[id(item)] = idx
            hay = " ".join((item.title, item.channel, item.snippet)).lower()
            toks = set(_tokenize(hay))
            self._haystacks.append(hay)
            self._tokens.append(toks)
            self._token_docs.update(toks)
        self.channels = sorted({i.channel for i in items if i.channel})
        self.dates = sorted(d for d in (i.date for i in items) if d)

    def search(
        self,
        query: str = "",
        channel: str = "",
        date_from: str = "",
        date_to: str = "",
        source: str = "",
        sort: str = "relevance",
        limit: int = 500,
    ) -> list[VideoItem]:
        query_tokens = _tokenize(query)
        channel_lc = channel.lower()
        results: list[VideoItem] = []
        for idx, item in enumerate(self.items):
            if channel_lc and item.channel.lower() != channel_lc:
                continue
            if source and item.source != source:
                continue
            if date_from and item.date and item.date < date_from:
                continue
            if date_to and item.date and item.date > date_to:
                continue
            if query_tokens:
                hay = self._haystacks[idx]
                toks = self._tokens[idx]
                # Every query token must appear somewhere (substring match
                # also allows partial words), ranked by token frequency.
                if not all(t in hay for t in query_tokens):
                    continue
            results.append(item)
        if sort == "newest":
            results.sort(key=lambda i: (i.date or "", i.title.lower()), reverse=True)
        elif sort == "oldest":
            results.sort(key=lambda i: (i.date or "~", i.title.lower()))
        elif query_tokens:
            def score(item: VideoItem) -> tuple:
                toks = self._tokens[self._by_id[id(item)]]
                matched = sum(1 for t in query_tokens if t in toks)
                return (-matched, item.date or "", item.title.lower())
            results.sort(key=score)
        else:
            results.sort(key=lambda i: (i.date or "", i.title.lower()), reverse=True)
        return results[:limit]

    def stats(self) -> dict:
        return {
            "total": len(self.items),
            "channels": len(self.channels),
            "sources": sorted({i.source for i in self.items}),
        }