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

let trendsLoaded = false;

async function toggleTrends() {
  const isOpen = !els.trendsDropdown.classList.contains("hidden");
  if (isOpen) return closeTrends();

  els.trendsDropdown.classList.remove("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "true");
  if (trendsLoaded) return;

  els.trendsDropdown.innerHTML = `<div class="trends-msg">Loading trends…</div>`;
  try {
    const res = await fetch("/api/trends");
    const data = await res.json();
    if (!res.ok || data.error) throw new Error(data.error || `HTTP ${res.status}`);
    const trends = data.trends || [];
    trendsLoaded = true;
    if (!trends.length) {
      els.trendsDropdown.innerHTML = `<div class="trends-msg">No trending keywords right now.</div>`;
      return;
    }
    els.trendsDropdown.innerHTML = trends.map((t) => `
      <button class="trends-item" role="option" data-keyword="${escapeHTML(t.keyword)}">
        <span class="trends-keyword">${escapeHTML(t.keyword)}</span>
        ${t.traffic ? `<span class="trends-traffic">${escapeHTML(t.traffic)}</span>` : ""}
      </button>`).join("");
  } catch (err) {
    els.trendsDropdown.innerHTML = `<div class="trends-msg">Failed to load trends: ${escapeHTML(err.message)}</div>`;
  }
}

function closeTrends() {
  els.trendsDropdown.classList.add("hidden");
  els.trendsBtn.setAttribute("aria-expanded", "false");
}

// ---------------------------------------------------------------- events

els.trendsBtn.addEventListener("click", toggleTrends);

document.addEventListener("click", (e) => {
  if (!e.target.closest(".trends-wrap")) closeTrends();
});

els.trendsDropdown.addEventListener("click", (e) => {
  const btn = e.target.closest(".trends-item[data-keyword]");
  if (!btn) return;
  els.search.value = btn.dataset.keyword;
  closeTrends();
  runSearch();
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