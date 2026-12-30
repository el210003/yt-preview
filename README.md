# YouTube Title Browser

A small local program to **search YouTube and browse video titles with their preview context** (channel, views, duration, publish date, description, thumbnail), so you can quickly pick one and open or inspect it.

## Features

- **Live YouTube search** — searches YouTube's public results directly. No API key, no account.
- **Card grid results** — thumbnails with duration badges, channel, views and publish date at a glance.
- **List view** — switch the results to a compact list with thumbnails, YouTube links and a short description; the choice is remembered across reloads.
- **Detail view** — click any card to open a full-size detail dialog: channel, full description, views, duration, date, URL, and the AI summary side by side.
- **AI summary** — summarize the video from its transcript with any OpenAI-compatible provider (opt-in, needs your own key). The button is always visible in the detail view's sticky header.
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
| View video details | Click any result card (full-size detail view) |
| Open video | "Open on YouTube ↗" button in the detail view |
| Copy URL | "Copy link" button |
| Sort results | Relevance / Newest / Oldest segmented control |
| Switch layout | Cards / List toggle next to the sort control |
| Browse trending searches | "🔥 Trending" button, then pick a **Location** and a **Category** |
| Summarize a video | "✨ Summarize this video" button in the detail view header (always visible, no scrolling needed) |
| Configure the summarizer | "⚙ Settings" button next to the Sort/View controls — edits base URL, model, API key and transcript cap, saved to `config.json` |

Command-line options:

```
--port PORT      Port for the local web server (default: 8000)
--host HOST      Bind address (default: 127.0.0.1)
```

## Desktop window (optional)

The same UI can run in its own window instead of a browser tab, using the
system web view (WebView2 on Windows, WKWebView on macOS, WebKitGTK on Linux)
through [pywebview](https://pywebview.flowrl.com/) — no Electron, no Chromium
bundle.

```bash
pip install -r requirements-desktop.txt
python desktop.py          # add --debug for the web view developer tools
```

- The server binds a free port on `127.0.0.1` for the lifetime of the window;
  `python app.py` is unchanged.
- Links that open a new window (e.g. **Open on YouTube ↗**) open in the default
  browser.
- Windows needs the WebView2 runtime (preinstalled on Windows 11 and updated
  Windows 10); Linux needs `python3-gi` and `gir1.2-webkit2-4.1`.

### Standalone exe

`build-desktop.bat` freezes the app with PyInstaller into
`dist\YouTubeTitleBrowser.exe` (single file, no Python install needed):

```bat
build-desktop.bat
```

In the frozen build `config.json` is read/written next to the executable
(portable install), falling back to `~/.yt-preview/config.json` for reading.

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

Three failure modes are kept apart:

- **502** — the upstream could not be read (network error, or a body that cannot be
  parsed: a truncated response, a captive portal, an error page served with HTTP 200).
  Google always publishes trends, so an unreadable body is never reported as
  "no trends right now". A transport failure is remembered for 45 s so a burst of
  requests does not hammer Google; an unreadable body is not remembered, because the
  next request may well get a good one.
- **503 + `Retry-After`** — the server is too busy to queue more upstream requests.
  That is not an upstream failure: it is never cached (a busy moment must not turn
  into a 45 s outage for that key) and it never degrades into the general list.
- **200 with an empty list** — only when the feed was read successfully and really
  has no items.

`GET /api/trends` also accepts `?refresh=1`, which skips the server-side cache
for that `(location, category)` key (the fresh value is written back). That is what
the "↻ Refresh" button uses, so it really re-reads the upstream instead of
returning the cached list for up to five minutes.

## AI summaries (external LLM)

Phase 1 of issue #5: the **transcript** of a video is summarized by an
external LLM. The provider is **vendor neutral** — any API that speaks the
OpenAI `chat/completions` protocol works. Nothing about a specific vendor
is hard-coded.

Phase 2 (getting the transcript from the audio with speech-to-text) is
**not** part of this: a video without a caption track has no summary.

### Where the button is

The **✨ Summarize this video** button sits in the action row of the detail
view's sticky header, right under the title: **"Open on YouTube ↗"**,
**"Copy link"** and **"✨ Summarize this video"** stand next to each other,
so the control is visible the moment the dialog opens and stays reachable
while reading - the button is never hidden (no key configured, no
transcript - it always says what is wrong instead).

The detail view is a full-screen dialog (up to 1200px wide) split into two
columns: the video details (thumbnail, full description, URL) on the left
and the summary on the right, stacking on narrow screens. The result renders
in full in the summary column - no height cap or small inner scroll box. The
dialog has an explicit `max-height` and scrolls **inside itself**, so a long
description or summary stays readable and never pushes the sticky header out
of the window.

### Configuration

Use the **⚙ Settings** button in the UI to edit the base URL, model, API
key and optional transcript cap. Saving writes `config.json` next to
`app.py`; the API key is never sent back to the browser (the field shows
only whether a key is stored, and leaving it blank keeps the saved key).
The dialog reads the values stored in the config file (`config.json` next
to `app.py`, falling back to `~/.yt-preview/config.json`) every time it
opens. Environment variables still win over the saved file at runtime, and
the dialog says which fields are set that way.

The configuration is read from the environment first, then from a JSON
config file:

| what | environment variable | `config.json` key |
|---|---|---|
| the API endpoint | `YT_SUMMARY_BASE_URL` | `base_url` |
| the model | `YT_SUMMARY_MODEL` | `model` |
| the API key | `YT_SUMMARY_API_KEY` | `api_key` |
| the transcript cap in characters (optional, default 200,000) | `YT_SUMMARY_MAX_TRANSCRIPT_CHARS` | `max_transcript_chars` |

`max_transcript_chars` bounds how much of the transcript is sent to the
model in one request. The default is **200,000 characters** (about 47,000
tokens / 4.5 hours of speech), so a long tutorial is sent whole. Lower it
when the configured model has a smaller context window; a transcript above
the cap is truncated and the answer says `"transcriptTruncated": true`.

The base url may be given with or without the version prefix: a base url
**without a path** (`https://api.example.com`) gets the usual `/v1`
appended, a base url **with a path** (`http://localhost:8888/v1`,
`https://api.example.com/openai/v1`) is used exactly as it is. The request
then goes to `<base url>/chat/completions`.

The config file is looked up in this order:

1. `config.json` **next to `app.py`**,
2. `~/.yt-preview/config.json`.

Both files are git-ignored (`config.json`, `*.local.json`), so a key that
is written there is never committed by accident. Every field is resolved
on its own: the environment wins over the files, and the file next to
`app.py` wins over the file in your home directory.

```bash
# Windows (PowerShell)
$env:YT_SUMMARY_BASE_URL = "https://api.example.com/v1"
$env:YT_SUMMARY_MODEL    = "some-model"
$env:YT_SUMMARY_API_KEY  = "your-key"
python app.py
```

```json
// config.json next to app.py (or ~/.yt-preview/config.json)
{
  "base_url": "https://api.example.com/v1",
  "model": "some-model",
  "api_key": "your-key"
}
```

**Without a configuration the app still works**: search, trends and the
transcript fetch are unchanged, and the summary button answers with
*"No summarizer API key configured."* (or which part is missing) instead of
crashing.

### What the summary is

`GET /api/summary?v=<videoId>` returns

```json
{
  "state": "ok",
  "videoId": "rHux0gMZ3Eg",
  "title": "Django Tutorial for Beginners",
  "language": {"code": "en", "name": "English (auto-generated)", "autoGenerated": true},
  "provider": "https://api.example.com/v1",
  "model": "some-model",
  "keyPoints": ["…", "…"],
  "abstract": "…",
  "transcriptWords": 10671,
  "transcriptTruncated": false,
  "cached": false
}
```

- the transcript is capped at **200,000 characters** by default, which is
  about 47,000 tokens / 4.5 hours of speech, so a long tutorial is sent
  whole; the optional `max_transcript_chars` setting changes the cap (lower
  it for a model with a smaller context window). Only a transcript above
  the cap is truncated; when that happened the answer says
  `"transcriptTruncated": true` and the UI shows a note,
- a successful summary is cached **per video id *and* per provider/model**,
  so a second click does not cost a second call (`"cached": true`) and a
  summary of another provider is never served under the new name,
- the provider and the model are always part of the answer, so it is
  always clear where a summary came from,
- one request has **one budget of 90 seconds** for the transcript fetch
  (at most 45 of them) *and* the provider call, so a request cannot pin a
  server thread for minutes. When the budget is over the answer is
  `timeout` (504).

### The states

Every answer has a `state`. The states are kept apart on purpose: "this
video has no transcript" is **not** a failure of the app and must not
look like one.

| state | HTTP | meaning |
|---|---|---|
| `ok` | 200 | the summary |
| `invalid_request` | 400 | missing or invalid video id |
| `no_transcript` | 404 | the video is playable but has no caption track |
| `video_unavailable` | 404 | the video cannot be played (removed / private / age-restricted / members-only) |
| `fetch_broken` | 502 | the transcript could not be read — YouTube changed something, or the caption track downloaded without a single cue |
| `network_error` | 502 | YouTube could not be reached |
| `not_configured` | 503 | no base url / model / key (the message says which) |
| `llm_timeout` | 504 | the provider did not answer in time |
| `llm_upstream_error` | 502 | the provider answered with 429/5xx (its status is in `status`) |
| `llm_empty` | 502 | the model answered without usable content |
| `llm_bad_response` | 502 | the answer was not the JSON that was asked for and could not be salvaged |
| `timeout` | 504 | the overall budget of the request (90 s) was over |

A failure is never cached as if it were a result — only a successful
summary is.

The technical detail of a failure (an HTTP status, a parser message, an
exception) goes into the log of the server; the browser only ever sees the
message of the state.

### How the transcript is found

The transcript comes from the video's own caption tracks, without an API
key. The fetch uses YouTube's innertube player endpoint with a short list
of known-good client versions (`KNOWN_CLIENTS` in `ytb/transcript.py`); if
YouTube retires one, the next one is tried, and if every client fails the
answer is `fetch_broken` — never a wrong "this video has no transcript".

A video that has a caption track but whose caption download carries **no
cue** is also `fetch_broken`: the timedtext urls answer 200 with an empty
body, and that must not be reported as "this video has no transcript".

### Privacy

> **The transcript text of the video is sent to the third-party API you
> configured. Everything else stays local.**
>
> The search, the trends, the thumbnail, the preview and the transcript
> itself are fetched by the local server; only the (capped) transcript
> text and the video title leave your machine — and only when you click
> "Summarize this video". The API key is only ever read from the
> environment or from a git-ignored config file; it is never written into
> the repository, never logged and never shown in the UI.

## Build stamp and stale clients

The server hashes the served assets (`index.html`, `app.js`, `style.css`) into a
short **build id** and

- sends `Cache-Control: no-cache, must-revalidate` with every static file, so the
  browser revalidates instead of running an old `app.js` against new markup,
- references the assets as `app.js?v=<build id>` and `style.css?v=<build id>`, so
  a new build is a new url and the old one is never reused,
- answers `GET /api/version` with `{"build": "<build id>"}` (`Cache-Control:
  no-store`).

An unchanged file is still answered with `304 Not Modified`, so a reload does not
re-download the whole asset set.

The client reads its own build id from the `?v=` of its script url, asks the
server for the current one and shows both in the corner of the page. When they
differ it says so loud and clear:

> ⚠ Client out of date (client build X, server build Y) — hard reload needed
> (Ctrl+Shift+R).

The client also survives a page whose markup does not match it: without the
trends panel it falls back to the dropdown, and if the trends cannot be opened
at all it says so in the status line instead of doing nothing.

## Project structure

```
youtube-title-browser/
├── README.md
├── requirements.txt
├── requirements-desktop.txt  # pywebview (optional desktop shell)
├── app.py               # Entry point: starts the local web server
├── desktop.py           # Optional desktop window (pywebview, system web view)
├── build-desktop.bat    # Builds dist\YouTubeTitleBrowser.exe with PyInstaller
├── ytb/
│   ├── __init__.py
│   ├── youtube_search.py # Live YouTube search (scrapes public results page)
│   ├── trends.py         # Google Trends: RSS feed + per-category page parser
│   ├── transcript.py     # Transcript of a video (caption tracks, no API key)
│   ├── summarizer.py     # Summary via an OpenAI-compatible provider + config
│   ├── model.py         # VideoItem dataclass (kept for Takeout loaders)
│   ├── loaders.py       # Takeout parsers (optional, unused by the UI)
│   └── search.py        # In-memory indexing & full-text search (optional)
├── static/
│   ├── index.html       # Single-page UI: hero search + card grid + modal
│   ├── style.css
│   └── app.js           # Search, sorting, card rendering, preview modal, trends
└── tests/
    ├── test_loaders.py
    ├── test_static_assets.py
    ├── test_summarizer.py
    ├── test_summary_visibility.py
    ├── test_transcript.py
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
- [x] AI summary of a video from its transcript (phase 1 of #5, external LLM)
- [ ] Transcript from the audio with speech-to-text (phase 2 of #5)
- [ ] Fuzzy search / highlighting of matched terms
- [ ] Saved collections & tags
- [ ] YouTube Data API mode (optional, requires API key)
- [ ] Google Takeout browsing (loaders exist in `ytb/loaders.py`, UI removed)

## License

MIT