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

Command-line options:

```
--port PORT      Port for the local web server (default: 8000)
--host HOST      Bind address (default: 127.0.0.1)
```

## Project structure

```
youtube-title-browser/
├── README.md
├── requirements.txt
├── app.py               # Entry point: starts the local web server
├── ytb/
│   ├── __init__.py
│   ├── youtube_search.py # Live YouTube search (scrapes public results page)
│   ├── model.py         # VideoItem dataclass (kept for Takeout loaders)
│   ├── loaders.py       # Takeout parsers (optional, unused by the UI)
│   └── search.py        # In-memory indexing & full-text search (optional)
├── static/
│   ├── index.html       # Single-page UI: hero search + card grid + modal
│   ├── style.css
│   └── app.js           # Search, sorting, card rendering, preview modal
└── tests/
    └── test_loaders.py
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
- [ ] Fuzzy search / highlighting of matched terms
- [ ] Saved collections & tags
- [ ] YouTube Data API mode (optional, requires API key)
- [ ] Google Takeout browsing (loaders exist in `ytb/loaders.py`, UI removed)

## License

MIT