/* YouTube Title Browser — front-end logic (no dependencies). */

const $ = (id) => document.getElementById(id);

const els = {
  search: $("search"),
  searchBtn: $("search-btn"),
  trendsBtn: $("trends-btn"),
  trendsPanel: $("trends-panel"),
  trendsDropdown: $("trends-dropdown"),
  trendsGeo: $("trends-geo"),
  trendsCategory: $("trends-category"),
  trendsContext: $("trends-context"),
  trendsRefresh: $("trends-refresh"),
  sortBtns: [...document.querySelectorAll(".sort-btn")],
  viewBtns: [...document.querySelectorAll(".view-btn")],
  status: $("status"),
  grid: $("grid"),
  empty: $("empty"),
  modal: $("modal"),
  modalClose: $("modal-close"),
  thumb: $("pv-thumb"),
  title: $("pv-title"),
  channel: $("pv-channel"),
  duration: $("pv-duration"),
  views: $("pv-views"),
  date: $("pv-date"),
  snippet: $("pv-snippet"),
  url: $("pv-url"),
  open: $("pv-open"),
  copy: $("pv-copy"),
  copyFeedback: $("copy-feedback"),
  summaryBtn: $("pv-summary-btn"),
  summaryBox: $("pv-summary-box"),
  summaryHint: $("pv-summary-hint"),
  settingsBtn: $("settings-btn"),
  settingsDialog: $("settings-dialog"),
  settingsClose: $("settings-close"),
  settingsCancel: $("settings-cancel"),
  settingsForm: $("settings-form"),
  settingsSave: $("settings-save"),
  settingsStatus: $("settings-status"),
  settingsFile: $("settings-file"),
  settingsBaseUrl: $("settings-base-url"),
  settingsModel: $("settings-model"),
  settingsApiKey: $("settings-api-key"),
  settingsKeyHint: $("settings-key-hint"),
  settingsMaxChars: $("settings-max-chars"),
  settingsEnvNote: $("settings-env-note"),
};

let items = [];
let sortMode = "newest";
let viewMode = "cards";  // cards | list
let modalItem = null;
const descCache = new Map();  // videoId -> full description
const VIEW_PREFS_KEY = "yt-preview.view";

// ---------------------------------------------------------------- helpers

function escapeHTML(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function setStatus(text, isError = false) {
  els.status.textContent = text;
  els.status.classList.toggle("hidden", !text);
  els.status.classList.toggle("error", isError);
}

// ---------------------------------------------------------------- build
//
// The server hashes the served assets into a short build id and references
// the assets with "?v=<build id>". The client reads its own build id from
// that url and compares it with the build the server reports at runtime,
// so a stale client says so instead of failing silently (issue #3).

function readClientBuild() {
  const scripts = [...document.querySelectorAll("script[src]")];
  const script = document.currentScript
    || scripts.find((s) => /(^|\/)app\.js(\?|$)/.test(s.getAttribute("src") || ""))
    || scripts[scripts.length - 1];
  if (!script) return "";
  try {
    const url = new URL(script.src || script.getAttribute("src"), window.location.href);
    return url.searchParams.get("v") || "";
  } catch {
    return "";
  }
}

const CLIENT_BUILD = readClientBuild();

async function fetchServerBuild() {
  try {
    const res = await fetch(`/api/version?ts=${Date.now()}`, { cache: "no-store" });
    if (!res.ok) return "";
    const data = await res.json().catch(() => ({}));
    return String((data && data.build) || "");
  } catch {
    return "";
  }
}

// The stamp is created by the script, so it also shows up on a page whose
// markup is older than the script.
function buildInfoElement() {
  let el = document.getElementById("build-info");
  if (!el) {
    el = document.createElement("footer");
    el.id = "build-info";
    el.className = "build-info";
    el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
  }
  return el;
}

async function showBuildInfo() {
  const el = buildInfoElement();
  const server = await fetchServerBuild();
  const client = CLIENT_BUILD;
  el.classList.remove("build-info-warn");
  if (!server) {
    el.textContent = client ? `build ${client}` : "build unknown";
    return;
  }
  if (client && client === server) {
    el.textContent = `build ${server}`;
    return;
  }
  el.classList.add("build-info-warn");
  el.textContent = `\u26a0 Client out of date (client build ${client || "unknown"}, `
    + `server build ${server}) \u2014 hard reload needed (Ctrl+Shift+R).`;
}

// ---------------------------------------------------------------- search

async function runSearch() {
  closeTrends();  // never leave the trending panel floating over the results
  const query = els.search.value.trim();
  if (!query) {
    setStatus("Type a query first.", true);
    return;
  }

  setStatus("Searching YouTube…");
  renderSkeletons();

  try {
    const res = await fetch(`/api/youtube?q=${encodeURIComponent(query)}&limit=20`);
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    items = applySort(data.results);
    renderGrid();
    setStatus(`${items.length} results for “${query}”`);
  } catch (err) {
    items = [];
    renderGrid();
    setStatus(`Search failed: ${err.message}`, true);
  }
}

function applySort(results) {
  if (sortMode === "relevance") return results;
  const byAge = (a, b) => {
    const av = a.age_days ?? Number.MAX_SAFE_INTEGER;
    const bv = b.age_days ?? Number.MAX_SAFE_INTEGER;
    return sortMode === "newest" ? av - bv : bv - av;
  };
  return [...results].sort(byAge);
}

// ---------------------------------------------------------------- rendering

function renderSkeletons() {
  els.empty.classList.add("hidden");
  els.grid.classList.toggle("list-view", viewMode === "list");
  if (viewMode === "list") {
    els.grid.innerHTML = Array.from({ length: 6 }, () => `
      <div class="list-item skeleton">
        <div class="list-thumb"></div>
        <div class="list-body">
          <div class="line"></div>
          <div class="line short"></div>
        </div>
      </div>`).join("");
    return;
  }
  els.grid.innerHTML = Array.from({ length: 8 }, () => `
    <div class="card skeleton">
      <div class="thumb-wrap"></div>
      <div class="line"></div>
      <div class="line short"></div>
    </div>`).join("");
}

function listMeta(it) {
  return [
    it.channel ? `<span class="channel">${escapeHTML(it.channel)}</span>` : "",
    it.views ? escapeHTML(it.views) : "",
    it.date ? escapeHTML(it.date) : "",
  ].filter(Boolean).join(" · ");
}

function renderList() {
  return items.map((it, i) => {
    const href = safeHref(it.url);
    return `
    <article class="list-item" data-index="${i}" tabindex="0" role="button"
             aria-label="${escapeHTML(it.title)}">
      <div class="list-thumb">
        ${it.thumbnail ? `<img src="${escapeHTML(it.thumbnail)}" alt="" loading="lazy">` : ""}
        ${it.duration ? `<span class="duration">${escapeHTML(it.duration)}</span>` : ""}
      </div>
      <div class="list-body">
        <div class="list-title">${escapeHTML(it.title)}</div>
        <div class="list-meta">${listMeta(it)}</div>
        ${href ? `<a class="list-link" href="${escapeHTML(href)}" target="_blank" rel="noopener">${escapeHTML(it.url)}</a>` : ""}
        ${it.snippet ? `<div class="list-desc">${escapeHTML(it.snippet)}</div>` : ""}
      </div>
    </article>`;
  }).join("");
}

function renderGrid() {
  els.grid.classList.toggle("list-view", viewMode === "list");
  if (!items.length) {
    els.grid.innerHTML = "";
    els.empty.classList.remove("hidden");
    return;
  }
  els.empty.classList.add("hidden");
  if (viewMode === "list") {
    els.grid.innerHTML = renderList();
    return;
  }
  els.grid.innerHTML = items.map((it, i) => `
    <article class="card" data-index="${i}" tabindex="0" role="button"
             aria-label="${escapeHTML(it.title)}">
      <div class="thumb-wrap">
        ${it.thumbnail ? `<img src="${escapeHTML(it.thumbnail)}" alt="" loading="lazy">` : ""}
        ${it.duration ? `<span class="duration">${escapeHTML(it.duration)}</span>` : ""}
      </div>
      <div class="body">
        <div class="title">${escapeHTML(it.title)}</div>
        <div class="meta">
          ${it.channel ? `<span class="channel">${escapeHTML(it.channel)}</span> · ` : ""}
          ${it.views ? escapeHTML(it.views) + " · " : ""}
          ${it.date ? escapeHTML(it.date) : ""}
        </div>
        ${it.snippet ? `<div class="desc">${escapeHTML(it.snippet)}</div>` : ""}
      </div>
    </article>`).join("");
}

function videoIdOf(url) {
  try {
    return new URL(url).searchParams.get("v") || "";
  } catch {
    return "";
  }
}

// ---------------------------------------------------------------- modal

function openModal(item) {
  modalItem = item;
  els.title.textContent = item.title;
  els.title.title = item.title;  // the title is clamped to two lines
  els.channel.textContent = item.channel || "Unknown channel";
  els.snippet.textContent = item.snippet || "No description.";  // brief first
  els.url.textContent = item.url;
  els.url.href = item.url;
  els.open.href = item.url;

  setBadge(els.duration, item.duration);
  setBadge(els.views, item.views);
  setBadge(els.date, item.date);

  if (item.thumbnail) {
    els.thumb.src = item.thumbnail;
    els.thumb.classList.remove("hidden");
  } else {
    els.thumb.classList.add("hidden");
  }

  els.copyFeedback.classList.add("hidden");
  resetSummary();  // a new video: the old summary must not stay visible
  els.modal.scrollTop = 0;  // a new video starts at the top of the detail view
  els.modal.showModal();
  loadFullDescription(item);  // upgrade to full description in the background
}

async function loadFullDescription(item) {
  const vid = videoIdOf(item.url);
  if (!vid) return;

  const cached = descCache.get(vid);
  if (cached && cached.trim()) {
    if (modalItem === item) els.snippet.textContent = cached;
    return;
  }
  try {
    const res = await fetch(`/api/description?v=${vid}`);
    const data = await res.json();
    if (!res.ok || typeof data.description !== "string") return;
    descCache.set(vid, data.description);  // cached even if empty (avoids refetch)
    if (data.description.trim() && modalItem === item && els.modal.open) {
      els.snippet.textContent = data.description;
    }
  } catch {
    // keep the brief description
  }
}

function setBadge(el, value) {
  el.textContent = value || "";
  el.classList.toggle("hidden", !value);
}

// -------------------------------------------------------------- summary
//
// The summary is produced by the server: it needs the transcript (from
// YouTube) and an external LLM provider. The client only renders what
// the server says. Every state has its own message here as well, so the
// UI never shows a generic "something went wrong" for a situation that
// has a plain explanation (for example: the video has no transcript).

const SUMMARY_ERROR_MESSAGES = {
  invalid_request: "Missing or invalid video id.",
  no_transcript: "This video has no transcript, so it cannot be summarized.",
  video_unavailable: "This video is not available.",
  fetch_broken: "The transcript fetch is currently broken - YouTube may have changed something.",
  network_error: "Could not reach YouTube.",
  not_configured: "No summarizer API key configured.",
  llm_timeout: "The summarizer timed out. Try again.",
  llm_upstream_error: "The summarizer provider returned an error.",
  llm_empty: "The summarizer returned an empty answer.",
  llm_bad_response: "The summarizer returned an unexpected answer.",
  timeout: "The request took too long. Try again.",
};

// The server answers with a curated message per state. A message that
// looks like a raw error (an exception, an upstream status, an
// unexpected failure) is ignored in favour of the text of the state: the
// technical detail belongs into the log of the server, not into the UI.
function looksLikeRawError(text) {
  return /traceback|exception|http \d|unexpected /i.test(text);
}

// A state that is not a failure of the app: it is a plain statement
// about the video, so it is rendered as an info box and not as an error.
const SUMMARY_INFO_STATES = new Set(["no_transcript"]);

const summaryState = { requestId: 0 };

function resetSummary() {
  summaryState.requestId++;  // a running request must not paint anymore
  if (els.summaryBox) {
    els.summaryBox.classList.add("hidden");
    els.summaryBox.innerHTML = "";
  }
  if (els.summaryHint) els.summaryHint.classList.remove("hidden");
  if (els.summaryBtn) {
    els.summaryBtn.disabled = false;
    els.summaryBtn.textContent = "✨ Summarize this video";
  }
}

async function loadSummary(item) {
  const vid = videoIdOf(item.url);
  if (!vid || !els.summaryBox) return;

  const requestId = ++summaryState.requestId;
  if (els.summaryBtn) els.summaryBtn.disabled = true;
  if (els.summaryHint) els.summaryHint.classList.add("hidden");
  els.summaryBox.classList.remove("hidden");
  els.summaryBox.innerHTML = '<div class="summary-loading">Summarizing…</div>';
  revealSummaryOnNarrowScreens();

  try {
    const res = await fetch(`/api/summary?v=${encodeURIComponent(vid)}`);
    const data = await res.json().catch(() => ({}));
    if (requestId !== summaryState.requestId) return;  // a newer click won
    if (!res.ok || data.state !== "ok") {
      renderSummaryError(data.state || "unknown", data.message);
    } else {
      renderSummary(data);
    }
  } catch {
    if (requestId !== summaryState.requestId) return;
    renderSummaryError("network_error", "");
  } finally {
    if (requestId === summaryState.requestId && els.summaryBtn) {
      els.summaryBtn.disabled = false;
    }
  }
}

function renderSummary(data) {
  const lang = data.language || {};
  const parts = [];

  parts.push(
    `<div class="summary-meta">Summarized by <strong>${escapeHTML(data.model || "?")}</strong>` +
    ` &middot; ${escapeHTML(data.provider || "?")}</div>`
  );
  const langLine = `Language: ${escapeHTML(lang.name || lang.code || "unknown")}` +
    ` (${escapeHTML(lang.code || "?")})`;
  parts.push(
    `<div class="summary-meta">${langLine}` +
    `${lang.autoGenerated ? " &middot; auto-generated captions" : ""}</div>`
  );

  if (data.transcriptTruncated) {
    parts.push(
      '<div class="summary-note">The transcript was too long: it was truncated' +
      ' before it was summarized.</div>'
    );
  }

  const points = Array.isArray(data.keyPoints) ? data.keyPoints : [];
  if (points.length) {
    parts.push(
      '<ul class="summary-points">' +
      points.map((p) => `<li>${escapeHTML(p)}</li>`).join("") +
      "</ul>"
    );
  }
  if (data.abstract) {
    parts.push(`<p class="summary-abstract">${escapeHTML(data.abstract)}</p>`);
  }
  if (data.cached) {
    parts.push('<div class="summary-note">Served from the server cache.</div>');
  }

  els.summaryBox.innerHTML = parts.join("");
  els.summaryBox.classList.remove("hidden");
}

function renderSummaryError(state, message) {
  const fallback = SUMMARY_ERROR_MESSAGES[state] || "The summary failed.";
  const serverMessage = message && !looksLikeRawError(message) ? message : "";
  const text = serverMessage || fallback;
  const kind = SUMMARY_INFO_STATES.has(state) ? "summary-info" : "summary-error";
  els.summaryBox.innerHTML =
    `<div class="${kind}" data-state="${escapeHTML(state)}">${escapeHTML(text)}</div>`;
  els.summaryBox.classList.remove("hidden");
}

// On narrow screens the detail view stacks: the summary pane sits below
// the description. Bring it into view once the button that asked for it
// starts loading, so the result is not hidden below the fold.
function revealSummaryOnNarrowScreens() {
  if (!els.summaryBox || !window.matchMedia("(max-width: 860px)").matches) return;
  els.summaryBox.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

// ---------------------------------------------------------------- trends

// Trends refresh window. The server caches the upstream feed for ~5
// minutes, the browser window is deliberately shorter (45 s) so a stale
// list is not shown for long. The two caches are NOT in sync - the
// server's TTL is the longer one.
const TRENDS_TTL_MS = 45 * 1000;
const TRENDS_PREFS_KEY = "yt-preview.trends.prefs";
const DEFAULT_GEO = "US";
const DEFAULT_CATEGORY = "All";

const trendsState = {
  status: "idle",        // idle | loading | loaded | error
  items: [],
  loadedAt: 0,
  error: "",
  geo: DEFAULT_GEO,
  category: DEFAULT_CATEGORY,
  source: "",            // "rss" | "category" | "fallback"
  categoryUnavailable: false,
  notice: "",
  activeIndex: -1,
  requestId: 0,
};

// Every trends element is optional: the client has to survive a page whose
// markup is older or newer than the script (issue #3).
function currentGeo() {
  return (els.trendsGeo && els.trendsGeo.value) || DEFAULT_GEO;
}

function currentCategory() {
  return (els.trendsCategory && els.trendsCategory.value) || DEFAULT_CATEGORY;
}

function currentCategoryId() {
  if (!els.trendsCategory) return "";
  const opt = els.trendsCategory.options[els.trendsCategory.selectedIndex];
  return opt && opt.dataset.id ? opt.dataset.id : "";
}

function trendsAreFresh() {
  return trendsState.status === "loaded"
      && trendsState.items.length > 0
      && trendsState.geo === currentGeo()
      && trendsState.category === currentCategory()
      && Date.now() - trendsState.loadedAt < TRENDS_TTL_MS;
}

// ------------------------------------------------------------ preferences

function hasOption(select, value) {
  if (!select || typeof value !== "string" || !value) return false;
  return [...select.options].some((o) => o.value === value);
}

// The last chosen location/category is remembered across reloads.
function loadTrendsPrefs() {
  let prefs = null;
  try {
    prefs = JSON.parse(localStorage.getItem(TRENDS_PREFS_KEY) || "null");
  } catch {
    prefs = null;
  }
  if (!prefs || typeof prefs !== "object") return;
  if (hasOption(els.trendsGeo, prefs.geo)) els.trendsGeo.value = prefs.geo;
  if (hasOption(els.trendsCategory, prefs.category)) {
    els.trendsCategory.value = prefs.category;
  } else if (prefs.categoryId) {
    // The label may have changed upstream - fall back to the id.
    const match = [...els.trendsCategory.options]
      .find((o) => o.dataset.id === String(prefs.categoryId));
    if (match) els.trendsCategory.value = match.value;
  }
}

function saveTrendsPrefs() {
  try {
    localStorage.setItem(TRENDS_PREFS_KEY, JSON.stringify({
      geo: currentGeo(),
      category: currentCategory(),
      categoryId: currentCategoryId(),
    }));
  } catch {
    // storage may be unavailable (private mode); the selection still works
  }
}

// ------------------------------------------------------------ rendering

function geoLabel() {
  const opt = els.trendsGeo ? els.trendsGeo.options[els.trendsGeo.selectedIndex] : null;
  return opt && opt.textContent ? opt.textContent : (trendsState.geo || DEFAULT_GEO);
}

function renderTrendsMeta() {
  if (!els.trendsContext) return;
  const category = trendsState.category || DEFAULT_CATEGORY;
  const label = category === DEFAULT_CATEGORY ? "All categories" : category;
  els.trendsContext.textContent = `${label} · ${geoLabel()}`;
}

// Only http(s) links are rendered: escapeHTML() escapes quotes but not a
// "javascript:" scheme, which would turn the href into a script URL.
function safeHref(url) {
  const value = String(url || "").trim();
  return /^https?:\/\//i.test(value) ? value : "";
}

function renderTrendsDropdown() {
  const dd = els.trendsDropdown;
  if (!dd || !dd.isConnected) return;
  dd.classList.remove("hidden");
  const state = trendsState;
  renderTrendsMeta();

  const notice = state.notice
    ? `<div class="trends-msg trends-msg-warn">${escapeHTML(state.notice)}</div>`
    : "";

  if (state.status === "loading") {
    dd.innerHTML = notice + `<div class="trends-msg">Loading trends…</div>`;
    return;
  }
  if (state.status === "error") {
    dd.innerHTML = notice
      + `<div class="trends-msg trends-msg-error">Could not load trends: ${escapeHTML(state.error)}</div>`;
    return;
  }
  if (state.status === "loaded" && state.items.length === 0) {
    dd.innerHTML = notice + `<div class="trends-msg">No trending keywords right now.</div>`;
    return;
  }
  if (state.status === "loaded") {
    const rows = state.items.map((t, i) => {
      const href = safeHref(t.link);
      return `
      <div class="trends-item" role="option" id="trends-option-${i}" tabindex="-1"
           aria-selected="${i === state.activeIndex}" data-index="${i}"
           data-keyword="${escapeHTML(t.keyword)}">
        <span class="trends-keyword">${escapeHTML(t.keyword)}</span>
        <span class="trends-side">
          ${t.traffic ? `<span class="trends-traffic">${escapeHTML(t.traffic)}</span>` : ""}
          ${href ? `<a class="trends-link" href="${escapeHTML(href)}" target="_blank"
                        rel="noopener" title="Open on Google Trends"
                        aria-label="Open ${escapeHTML(t.keyword)} on Google Trends">↗</a>` : ""}
        </span>
      </div>`;
    });
    dd.innerHTML = notice + rows.join("");
  }
}

// The server tells us the category it actually resolved; keep the select
// and the label in sync with the data we got back.
//
// The list is merged, never replaced: a category that upstream renames
// must not silently change the options under the user or reset the
// selection. Unknown categories are added, known ones keep their place
// and their id is refreshed.
function applyServerCategories(categories) {
  if (!els.trendsCategory) return;  // the picker is missing in older markup
  if (!Array.isArray(categories) || !categories.length) return;
  const current = currentCategory();
  const currentId = currentCategoryId();

  const server = new Map();
  categories.forEach((c) => {
    if (c && c.name) server.set(String(c.name), String(c.id ?? ""));
  });

  [...els.trendsCategory.options].forEach((opt) => {
    if (opt.value === DEFAULT_CATEGORY) return;
    const id = server.get(opt.value);
    if (id !== undefined) opt.dataset.id = id;  // refresh a changed id
  });

  server.forEach((id, name) => {
    if (hasOption(els.trendsCategory, name)) return;
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    opt.dataset.id = id;
    els.trendsCategory.appendChild(opt);
  });

  if (hasOption(els.trendsCategory, current)) {
    els.trendsCategory.value = current;
  } else if (currentId) {
    // The label changed upstream - keep the category by its id.
    const match = [...els.trendsCategory.options].find((o) => o.dataset.id === currentId);
    els.trendsCategory.value = match ? match.value : DEFAULT_CATEGORY;
  } else {
    els.trendsCategory.value = DEFAULT_CATEGORY;
  }
}

// ------------------------------------------------------------ loading

async function loadTrends({ force = false, refresh = false } = {}) {
  const geo = currentGeo();
  const category = currentCategory();
  const changed = geo !== trendsState.geo || category !== trendsState.category;
  if (trendsState.status === "loading" && !changed) return;
  if (!force && !changed && trendsAreFresh()) return;

  const requestId = ++trendsState.requestId;
  trendsState.geo = geo;
  trendsState.category = category;
  trendsState.status = "loading";
  trendsState.error = "";
  trendsState.items = [];
  trendsState.activeIndex = -1;
  trendsState.notice = "";
  renderTrendsDropdown();

  try {
    // "refresh" makes the server skip its own cache for this key, so the
    // ↻ Refresh button really re-reads the upstream.
    const query = new URLSearchParams({ geo, category });
    if (refresh) query.set("refresh", "1");
    const res = await fetch(`/api/trends?${query.toString()}`);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error((data && data.error) || `HTTP ${res.status}`);
    if (requestId !== trendsState.requestId) return;  // a newer request won

    const trends = Array.isArray(data.trends) ? data.trends : [];
    trendsState.items = trends
      .filter((t) => t && typeof t.keyword === "string" && t.keyword.trim())
      .map((t) => ({
        keyword: String(t.keyword).trim(),
        traffic: String(t.traffic || "").trim(),
        link: String(t.link || "").trim(),
      }));
    trendsState.status = "loaded";
    trendsState.loadedAt = Date.now();
    trendsState.source = String(data.source || "");
    trendsState.categoryUnavailable = data.categoryUnavailable === true;

    applyServerCategories(data.categories);
    if (data.category && hasOption(els.trendsCategory, data.category)) {
      els.trendsCategory.value = data.category;
      trendsState.category = data.category;
    }
    if (category !== DEFAULT_CATEGORY && trendsState.category === DEFAULT_CATEGORY) {
      trendsState.notice = `“${category}” is not available for ${geoLabel()} — showing the general list.`;
    } else if (trendsState.categoryUnavailable) {
      trendsState.notice =
        `Category trends are unavailable for ${geoLabel()} — showing the general list.`;
    }
  } catch (err) {
    if (requestId !== trendsState.requestId) return;
    trendsState.status = "error";
    trendsState.error = err.message || String(err);
    trendsState.items = [];
  }
  renderTrendsDropdown();
}

// The element that is shown and hidden. Markup from before the panel
// existed hides the dropdown itself, so fall back to it: a client that runs
// against a mismatched DOM must never die silently (issue #3).
function trendsContainer() {
  if (els.trendsPanel && els.trendsPanel.isConnected) return els.trendsPanel;
  if (els.trendsDropdown && els.trendsDropdown.isConnected) return els.trendsDropdown;
  return null;
}

function trendsAreOpen() {
  const box = trendsContainer();
  return !!box && !box.classList.contains("hidden");
}

// A broken trends feature has to say so - a silent failure is exactly what
// made issue #3 so hard to diagnose.
function showTrendsError(message) {
  let shown = false;
  try {
    const box = trendsContainer();
    if (box) box.classList.remove("hidden");
  } catch {
    // the trends area is optional
  }
  try {
    if (els.status) {
      setStatus(message, true);
      shown = true;
    }
  } catch {
    // the status line is optional
  }
  try {
    if (els.trendsDropdown && els.trendsDropdown.isConnected) {
      els.trendsDropdown.innerHTML =
        `<div class="trends-msg trends-msg-error">${escapeHTML(message)}</div>`;
      shown = true;
    }
  } catch {
    // ignore
  }
  if (!shown) {
    try {
      console.error("[trends]", message);
    } catch {
      // ignore
    }
  }
}

function openTrends() {
  const box = trendsContainer();
  if (!box || !els.trendsDropdown || !els.trendsDropdown.isConnected) {
    showTrendsError(
      "Trending is not available on this page version \u2014 please reload the page."
    );
    return false;
  }
  box.classList.remove("hidden");
  // The dropdown is hidden in the markup - show it whenever the trends are
  // on screen, also when the list was already loaded.
  if (els.trendsDropdown) els.trendsDropdown.classList.remove("hidden");
  if (els.trendsBtn) els.trendsBtn.setAttribute("aria-expanded", "true");
  if (!trendsAreFresh() && trendsState.status !== "loading") {
    loadTrends();
  }
  return true;
}

function closeTrends() {
  const box = trendsContainer();
  if (!box) return;
  if (box.classList.contains("hidden")) return;
  box.classList.add("hidden");
  if (els.trendsBtn) els.trendsBtn.setAttribute("aria-expanded", "false");
  setActiveTrend(-1);
}

function toggleTrends() {
  if (trendsAreOpen()) closeTrends(); else openTrends();
}

// ------------------------------------------------------------ listbox keys

function setActiveTrend(index) {
  const items = trendsState.items;
  trendsState.activeIndex = index;
  const dd = els.trendsDropdown;
  if (!dd) return;
  dd.querySelectorAll(".trends-item").forEach((el) => {
    const active = Number(el.dataset.index) === index;
    el.setAttribute("aria-selected", active ? "true" : "false");
  });
  if (index >= 0 && index < items.length) {
    dd.setAttribute("aria-activedescendant", `trends-option-${index}`);
    const el = document.getElementById(`trends-option-${index}`);
    if (el && el.scrollIntoView) el.scrollIntoView({ block: "nearest" });
  } else {
    dd.removeAttribute("aria-activedescendant");
  }
}

function selectTrend(keyword) {
  if (!keyword) return;
  els.search.value = keyword;
  closeTrends();
  runSearch();
}

// ---------------------------------------------------------------- events

if (els.trendsBtn) {
  els.trendsBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    try {
      toggleTrends();
    } catch (err) {
      // A failing handler must not kill the button for good.
      showTrendsError(`Trending failed: ${err && err.message ? err.message : err}`);
    }
  });
}

document.addEventListener("click", (e) => {
  if (!e.target.closest(".trends-wrap")) closeTrends();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && trendsAreOpen()) {
    closeTrends();
    if (els.trendsBtn) els.trendsBtn.focus();
  }
});

// A new location or category: refetch and drop any stale error state.
if (els.trendsGeo) {
  els.trendsGeo.addEventListener("change", () => {
    saveTrendsPrefs();
    loadTrends({ force: true });
  });
}

if (els.trendsCategory) {
  els.trendsCategory.addEventListener("change", () => {
    saveTrendsPrefs();
    loadTrends({ force: true });
  });
}

if (els.trendsRefresh) {
  els.trendsRefresh.addEventListener("click", (e) => {
    e.stopPropagation();
    // Skip the server cache as well, otherwise the button could return the
    // very same list for up to five minutes.
    loadTrends({ force: true, refresh: true });
  });
}

if (els.trendsDropdown) {
  els.trendsDropdown.addEventListener("click", (e) => {
    const link = e.target.closest("a.trends-link");
    if (link) {
      e.stopPropagation();  // opening the article must not start a search
      return;
    }
    const item = e.target.closest(".trends-item[data-keyword]");
    if (!item) return;
    selectTrend(item.dataset.keyword);
  });

  // Listbox keyboard support: arrow keys move the active option, Enter or
  // Space picks it, the active option is announced via aria-activedescendant.
  els.trendsDropdown.addEventListener("keydown", (e) => {
    const items = trendsState.items;
    if (!items.length) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const delta = e.key === "ArrowDown" ? 1 : -1;
      const next = (trendsState.activeIndex + delta + items.length) % items.length;
      setActiveTrend(next);
      return;
    }
    if (e.key === "Home") {
      e.preventDefault();
      setActiveTrend(0);
      return;
    }
    if (e.key === "End") {
      e.preventDefault();
      setActiveTrend(items.length - 1);
      return;
    }
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      const active = items[trendsState.activeIndex];
      if (active) selectTrend(active.keyword);
    }
  });
}

els.searchBtn.addEventListener("click", runSearch);
els.search.addEventListener("keydown", (e) => {
  if (e.key === "Enter") runSearch();
});

els.sortBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    els.sortBtns.forEach((b) => b.classList.toggle("active", b === btn));
    sortMode = btn.dataset.sort;
    if (items.length) {
      items = applySort(items);
      renderGrid();
    }
  });
});

function setViewMode(mode, { persist = true } = {}) {
  viewMode = mode === "list" ? "list" : "cards";
  els.viewBtns.forEach((b) => {
    const active = b.dataset.view === viewMode;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", active ? "true" : "false");
  });
  if (els.grid.querySelector(".skeleton")) renderSkeletons();
  else if (items.length || els.grid.children.length) renderGrid();
  if (persist) {
    try { localStorage.setItem(VIEW_PREFS_KEY, viewMode); } catch { /* unavailable */ }
  }
}

els.viewBtns.forEach((btn) => {
  btn.addEventListener("click", () => setViewMode(btn.dataset.view));
});

// The last chosen layout is remembered across reloads.
(function loadViewPref() {
  let saved = "";
  try { saved = localStorage.getItem(VIEW_PREFS_KEY) || ""; } catch { /* unavailable */ }
  setViewMode(saved, { persist: false });
})();

els.grid.addEventListener("click", (e) => {
  if (e.target.closest("a")) return;  // the list's link opens YouTube directly
  const entry = e.target.closest("[data-index]");
  if (entry) openModal(items[Number(entry.dataset.index)]);
});

els.grid.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const entry = e.target.closest("[data-index]");
  if (entry && !e.target.closest("a")) openModal(items[Number(entry.dataset.index)]);
});

els.modalClose.addEventListener("click", () => els.modal.close());

els.modal.addEventListener("click", (e) => {
  if (e.target === els.modal) els.modal.close();  // backdrop click
});

els.copy.addEventListener("click", async () => {
  const item = items.find((it) => it.url === els.url.href);
  if (!item) return;
  try {
    await navigator.clipboard.writeText(item.url);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = item.url;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
  els.copyFeedback.classList.remove("hidden");
  setTimeout(() => els.copyFeedback.classList.add("hidden"), 1500);
});

// The summary is fetched on demand: it costs an external LLM call, so it
// is never started without a click.
if (els.summaryBtn) {
  els.summaryBtn.addEventListener("click", () => {
    if (modalItem) loadSummary(modalItem);
  });
}

// ---------------------------------------------------------------- settings

function setSettingsStatus(text, kind = "") {
  els.settingsStatus.textContent = text;
  els.settingsStatus.classList.toggle("ok", kind === "ok");
  els.settingsStatus.classList.toggle("error", kind === "error");
}

function renderSettings(data) {
  els.settingsBaseUrl.value = data.base_url || "";
  els.settingsModel.value = data.model || "";
  els.settingsMaxChars.value = data.max_transcript_chars ?? "";
  els.settingsApiKey.value = "";
  els.settingsFile.textContent = data.config_file || "config.json";

  if (data.api_key_from_env) {
    els.settingsApiKey.placeholder = "Set by environment variable";
  } else if (data.api_key_set) {
    els.settingsApiKey.placeholder = "Saved — leave blank to keep";
  } else {
    els.settingsApiKey.placeholder = "sk-…";
  }
  if (data.api_key_from_env) {
    els.settingsKeyHint.textContent = "The API key comes from the environment and overrides the saved file.";
  } else if (data.api_key_set) {
    els.settingsKeyHint.textContent = "A key is saved. Leave this blank to keep it.";
  } else {
    els.settingsKeyHint.textContent = "No key saved yet.";
  }

  const envKeys = Array.isArray(data.env_overrides) ? data.env_overrides : [];
  if (envKeys.length) {
    els.settingsEnvNote.textContent =
      `Set by environment variables (they take precedence over the saved file): ${envKeys.join(", ")}.`;
    els.settingsEnvNote.classList.remove("hidden");
  } else {
    els.settingsEnvNote.classList.add("hidden");
  }
}

async function openSettings() {
  setSettingsStatus("Loading…");
  if (!els.settingsDialog.open) els.settingsDialog.showModal();
  try {
    const res = await fetch(`/api/settings?ts=${Date.now()}`, { cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setSettingsStatus(data.error || `Could not load settings (HTTP ${res.status}).`, "error");
      return;
    }
    renderSettings(data);
    setSettingsStatus("");
  } catch (err) {
    setSettingsStatus(`Could not load settings: ${err.message}`, "error");
  }
}

async function saveSettings() {
  const payload = {
    base_url: els.settingsBaseUrl.value.trim(),
    model: els.settingsModel.value.trim(),
    api_key: els.settingsApiKey.value.trim(),
    max_transcript_chars: els.settingsMaxChars.value.trim(),
  };
  setSettingsStatus("Saving…");
  els.settingsSave.disabled = true;
  try {
    const res = await fetch("/api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      setSettingsStatus(data.error || `Save failed (HTTP ${res.status}).`, "error");
      if (data.field === "base_url") els.settingsBaseUrl.focus();
      if (data.field === "max_transcript_chars") els.settingsMaxChars.focus();
      return;
    }
    renderSettings(data);
    setSettingsStatus(`Saved to ${data.config_file || "config.json"}`, "ok");
  } catch (err) {
    setSettingsStatus(`Save failed: ${err.message}`, "error");
  } finally {
    els.settingsSave.disabled = false;
  }
}

if (els.settingsBtn) els.settingsBtn.addEventListener("click", openSettings);
if (els.settingsClose) els.settingsClose.addEventListener("click", () => els.settingsDialog.close());
if (els.settingsCancel) els.settingsCancel.addEventListener("click", () => els.settingsDialog.close());
if (els.settingsForm) {
  els.settingsForm.addEventListener("submit", (e) => {
    e.preventDefault();
    saveSettings();
  });
}
if (els.settingsDialog) {
  els.settingsDialog.addEventListener("click", (e) => {
    if (e.target === els.settingsDialog) els.settingsDialog.close();
  });
}

// Remember the location/category the user picked last.
loadTrendsPrefs();

// Tell which build is running and warn about a stale client.
showBuildInfo();
