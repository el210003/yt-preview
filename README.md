# YouTube Title Browser

A small local program to **browse YouTube video titles with their preview context** (channel, description/snippet, date, duration, thumbnail) and **search/filter** them, so you can quickly pick one and open or inspect it.

## Features

- **Title list view** — scrollable list of all video titles from your data source.
- **Preview context pane** — select a title to see its context:
  - Channel name
  - Description / snippet
  - Publish or watch date
  - URL (click to open in browser)
  - Thumbnail (if available)
- **Search** — instant full-text search across titles and context (channel, description).
- **Filter** — optional filters by date range or channel.
- **Select & open** — click a result to open the video on YouTube, or copy its URL.
- **100% local** — data never leaves your machine (no API calls, no tracking).

## Data source

The program reads a **Google Takeout export** (your own YouTube data):

1. Go to [Google Takeout](https://takeout.google.com/) → select only **YouTube and YouTube Music**.
2. Choose the **JSON** format (recommended) and download the archive.
3. Extract it, then point the app at the relevant files, e.g.:
   - `videos-watch-history.json` — watch history with titles and URLs
   - `searches.json` — your search queries
   - `my_uploads/`, `subscriptions/` — other collections

> Alternative sources (YouTube Data API, plain JSON/CSV files, live scraping) can be added later via a pluggable loader — see [Extending](#extending).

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

pip install -r requirements.txt
```

## Usage

```bash
python app.py --data "C:/path/to/takeout"
```

Then open **http://127.0.0.1:8000** in your browser.

| Action | How |
|---|---|
| Search titles & context | Type in the search box (updates as you type) |
| View preview context | Click any title in the list |
| Open video | Click the URL / "Open on YouTube" button in the preview pane |
| Copy URL | "Copy link" button |
| Filter by date/channel | Sidebar filters |

Command-line options:

```
--data PATH      Path to extracted Takeout folder (required)
--port PORT      Port for the local web server (default: 8000)
--host HOST      Bind address (default: 127.0.0.1)
```

## Project structure

```
youtube-title-browser/
├── README.md
├── requirements.txt
├── app.py               # Entry point: loads data, starts web server
├── ytb/
│   ├── __init__.py
│   ├── loaders.py       # Takeout parsers (watch history, searches, uploads)
│   ├── model.py         # VideoItem dataclass (title, url, channel, date, snippet)
│   └── search.py        # In-memory indexing & full-text search
├── static/
│   ├── index.html       # Single-page UI: list + preview pane + search box
│   ├── style.css
│   └── app.js           # Search-as-you-type, selection, preview rendering
└── tests/
    └── test_loaders.py
```

## Extending

`ytb/loaders.py` exposes a simple interface — implement `load(path) -> list[VideoItem]` for a new source and register it in `app.py`:

```python
class ApiLoader:
    def load(self, path): ...   # e.g. YouTube Data API results
```

## Roadmap

- [ ] Takeout JSON loaders (watch history, searches, uploads)
- [ ] CSV fallback loader
- [ ] Fuzzy search / highlighting of matched terms
- [ ] Saved collections & tags
- [ ] YouTube Data API mode (optional, requires API key)

## License

MIT