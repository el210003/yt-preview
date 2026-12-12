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
};

let items = [];
let sortMode = "newest";
let modalItem = null;
const descCache = new Map();  // videoId -> full description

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
  els.grid.innerHTML = Array.from({ length: 8 }, () => `
    <div class="card skeleton">
      <div class="thumb-wrap"></div>
      <div class="line"></div>
      <div class="line short"></div>
    </div>`).join("");
}

function renderGrid() {
  if (!items.length) {
    els.grid.innerHTML = "";
    els.empty.classList.remove("hidden");
    return;
  }
  els.empty.classList.add("hidden");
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

function currentGeo() {
  return els.trendsGeo.value || DEFAULT_GEO;
}

function currentCategory() {
  return els.trendsCategory.value || DEFAULT_CATEGORY;
}

function currentCategoryId() {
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
  if (typeof value !== "string" || !value) return false;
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
  const opt = els.trendsGeo.options[els.trendsGeo.selectedIndex];
  return opt && opt.textContent ? opt.textContent : (trendsState.geo || DEFAULT_GEO);
}

function renderTrendsMeta() {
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

function openTrends() {
  els.trendsPanel.classList.remove("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "true");
  if (!trendsAreFresh() && trendsState.status !== "loading") {
    loadTrends();
  }
}

function closeTrends() {
  if (els.trendsPanel.classList.contains("hidden")) return;
  els.trendsPanel.classList.add("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "false");
  setActiveTrend(-1);
}

function toggleTrends() {
  const isOpen = !els.trendsPanel.classList.contains("hidden");
  if (isOpen) closeTrends(); else openTrends();
}

// ------------------------------------------------------------ listbox keys

function setActiveTrend(index) {
  const items = trendsState.items;
  trendsState.activeIndex = index;
  const dd = els.trendsDropdown;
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

els.trendsBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  toggleTrends();
});

document.addEventListener("click", (e) => {
  if (!e.target.closest(".trends-wrap")) closeTrends();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !els.trendsPanel.classList.contains("hidden")) {
    closeTrends();
    els.trendsBtn.focus();
  }
});

// A new location or category: refetch and drop any stale error state.
els.trendsGeo.addEventListener("change", () => {
  saveTrendsPrefs();
  loadTrends({ force: true });
});

els.trendsCategory.addEventListener("change", () => {
  saveTrendsPrefs();
  loadTrends({ force: true });
});

els.trendsRefresh.addEventListener("click", (e) => {
  e.stopPropagation();
  // Skip the server cache as well, otherwise the button could return the
  // very same list for up to five minutes.
  loadTrends({ force: true, refresh: true });
});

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

els.grid.addEventListener("click", (e) => {
  const card = e.target.closest(".card[data-index]");
  if (card) openModal(items[Number(card.dataset.index)]);
});

els.grid.addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const card = e.target.closest(".card[data-index]");
  if (card) openModal(items[Number(card.dataset.index)]);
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

// Remember the location/category the user picked last.
loadTrendsPrefs();