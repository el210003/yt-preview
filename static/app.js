/* YouTube Title Browser — front-end logic (no dependencies). */

const $ = (id) => document.getElementById(id);

const els = {
  search: $("search"),
  searchBtn: $("search-btn"),
  trendsBtn: $("trends-btn"),
  trendsDropdown: $("trends-dropdown"),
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

// Trends refresh window. The server caches upstream for ~5 minutes; we
// keep the client cache in sync so users see new trends without a reload
// but don't re-fetch on every dropdown open.
const TRENDS_TTL_MS = 5 * 60 * 1000;
const trendsState = { status: "idle", items: [], loadedAt: 0, error: "" };

function trendsAreFresh() {
  return trendsState.status === "loaded"
      && trendsState.items.length > 0
      && Date.now() - trendsState.loadedAt < TRENDS_TTL_MS;
}

function renderTrendsDropdown() {
  const dd = els.trendsDropdown;
  const state = trendsState;
  if (state.status === "loading") {
    dd.innerHTML = `<div class="trends-msg">Loading trends…</div>`;
    return;
  }
  if (state.status === "error") {
    dd.innerHTML = `<div class="trends-msg">Failed to load trends: ${escapeHTML(state.error)}</div>`;
    return;
  }
  if (state.status === "loaded" && state.items.length === 0) {
    dd.innerHTML = `<div class="trends-msg">No trending keywords right now.</div>`;
    return;
  }
  if (state.status === "loaded") {
    dd.innerHTML = state.items.map((t) => `
      <div class="trends-item" role="option" tabindex="0" data-keyword="${escapeHTML(t.keyword)}">
        <span class="trends-keyword">${escapeHTML(t.keyword)}</span>
        ${t.traffic ? `<span class="trends-traffic">${escapeHTML(t.traffic)}</span>` : ""}
      </div>`).join("");
  }
}

async function loadTrends({ force = false } = {}) {
  if (trendsState.status === "loading") return;
  if (!force && trendsAreFresh()) return;

  trendsState.status = "loading";
  trendsState.error = "";
  renderTrendsDropdown();

  try {
    const res = await fetch("/api/trends");
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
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
  } catch (err) {
    trendsState.status = "error";
    trendsState.error = err.message || String(err);
    trendsState.items = [];
  }
  renderTrendsDropdown();
}

function openTrends() {
  els.trendsDropdown.classList.remove("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "true");
  if (!trendsAreFresh() && trendsState.status !== "loading") {
    loadTrends();
  }
}

function closeTrends() {
  if (els.trendsDropdown.classList.contains("hidden")) return;
  els.trendsDropdown.classList.add("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "false");
}

function toggleTrends() {
  const isOpen = !els.trendsDropdown.classList.contains("hidden");
  if (isOpen) closeTrends(); else openTrends();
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
  if (e.key === "Escape" && !els.trendsDropdown.classList.contains("hidden")) {
    closeTrends();
    els.trendsBtn.focus();
  }
});

els.trendsDropdown.addEventListener("click", (e) => {
  const item = e.target.closest(".trends-item[data-keyword]");
  if (!item) return;
  els.search.value = item.dataset.keyword;
  closeTrends();
  runSearch();
});

els.trendsDropdown.addEventListener("keydown", (e) => {
  const item = e.target.closest(".trends-item[data-keyword]");
  if (!item) return;
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    els.search.value = item.dataset.keyword;
    closeTrends();
    runSearch();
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