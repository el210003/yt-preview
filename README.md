# YouTube Title Browser

A small local program to **search YouTube and browse video titles with their preview context** (channel, views, duration, publish date, description, thumbnail), so you can quickly pick one and open or inspect it.

## Features

- **Live YouTube search** — searches YouTube's public results directly. No API key, no account.
- **Card grid results** — thumbnails with duration badges, channel, views and publish date at a glance.
- **Preview modal** — click any card for full context: channel, description, views, duration, date, URL.
- **Sort** — by relevance, newest or oldest (live videos sort as newest).
- **Select & open** — open the video on YouTube or copy its URL.
- **100% local** — the server runs on your machine; results are cached briefly in memory.

## Requirements

- Python **3.10+**

## Installation

```bash
git clone <this-repo>
cd youtube-title-browser
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

pip install -r requirements.txt   # no third-party deps, stdlib only
```

## Usage

```bash
python app.py
```

Then open **http://127.0.0.1:8000** in your browser, type a query and press **Search** (or Enter).

| Action | How |
|---|---|
| Search YouTube | Type in the search bar, press Enter or click Search |
| View preview context | Click any result card |
| Open video | "Open on YouTube ↗" button in the modal |
| Copy URL | "Copy link" button |
| Sort results | Relevance / Newest / Oldest segmented control |
| Browse trending searches | "🔥 Trending" button, then pick a **Location** and a **Category** |

Command-line options:

```
--port PORT      Port for the local web server (default: 8000)
--host HOST      Bind address (default: 127.0.0.1)
```

## Trending searches

The **🔥 Trending** button opens a panel with two pickers:

- **Location** — the country whose trends are shown (US, TW, HK, JP, GB, KR, DE, FR,
  SG, AU, CA, IN, IT, ES, BR, MX). The choice is remembered in the browser.
- **Category** — `All categories` or one of the 19 Google Trends categories. The
  category ids are read from the Trends page itself (they are not stable over time)
  and cached; a static table is only used as a fallback.

Two upstream sources are used:

- the public RSS feed `https://trends.google.com/trending/rss?geo=<geo>` for the
  general list (it ignores the category parameter),
- the trends page `https://trends.google.com/trending?geo=<geo>&category=<id>` for
  per-category lists. Its data is an inline JSON payload
  (`AF_initDataCallback({key: 'ds:0', …})`) which is parsed as JSON, never with a
  regex over the raw HTML.

If the category page cannot be read, the panel falls back to the general list and
says so ("Category trends are unavailable …"). Upstream failures are reported as an
error (HTTP 502) and are never cached as an empty list.

## Project structure

```
youtube-title-browser/
├── README.md
├── requirements.txt
├── app.py               # Entry point: starts the local web server
├── ytb/
│   ├── __init__.py
│   ├── youtube_search.py # Live YouTube search (scrapes public results page)
│   ├── trends.py         # Google Trends: RSS feed + per-category page parser
│   ├── model.py         # VideoItem dataclass (kept for Takeout loaders)
│   ├── loaders.py       # Takeout parsers (optional, unused by the UI)
│   └── search.py        # In-memory indexing & full-text search (optional)
├── static/
│   ├── index.html       # Single-page UI: hero search + card grid + modal
│   ├── style.css
│   └── app.js           # Search, sorting, card rendering, preview modal, trends
└── tests/
    ├── test_loaders.py
    └── test_trends.py
```

## How the search works

`ytb/youtube_search.py` fetches `https://www.youtube.com/results?search_query=...`
with a browser-like user agent, extracts the embedded `ytInitialData` JSON and
parses video renderers (title, channel, views, duration, publish time,
thumbnail, description). Relative dates ("3y ago", "4d ago") are converted to
approximate ages for sorting. Results are cached for 5 minutes per query.

> This is unofficial scraping: if YouTube changes their page markup, search may
> break until the parser is updated. The UI will show a readable error instead.

## Roadmap

- [x] Live YouTube search (scraping, no API key)
- [x] Modern card-grid UI with preview modal
- [x] Trending searches per location and category
- [ ] Fuzzy search / highlighting of matched terms
- [ ] Saved collections & tags
- [ ] YouTube Data API mode (optional, requires API key)
- [ ] Google Takeout browsing (loaders exist in `ytb/loaders.py`, UI removed)

## License

MIT