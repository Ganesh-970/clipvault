/* ClipVault 2.0 Frontend — Privacy-First Windows Clipboard Manager */

const PAGE_SIZE = 60;

const state = {
  items: [],
  totalMatching: 0,
  hasMore: false,
  stats: null,
  status: null,
  settings: null,
  hotkeysStatus: {},
  category: "all",
  collectionId: "",
  tag: "",
  dateRange: "",
  search: "",
  sort: "newest",
  view: localStorage.getItem("clipvault_view") || "grid",
  selectMode: false,
  selectedIds: new Set(),
  revealedIds: new Set(),
  focusedIndex: -1,
  selectedId: null,
  detailItem: null,
  detailTags: [],
  editMode: false,
  ctxItemId: null,
  activeAiRequestId: null,
  aiStatus: null,
  ocrStatus: null,
  eventSource: null,
  confirmAction: null,
  confirmRequiredText: "",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function escapeRegExp(str) {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function highlightText(text, query) {
  const escaped = escapeHtml(text);
  const q = (query || "").trim();
  if (!q) return escaped;
  const tokens = q.split(/\s+/).filter((t) => t.length >= 2).slice(0, 6);
  if (!tokens.length) return escaped;
  const pat = new RegExp(`(${tokens.map(escapeRegExp).join("|")})`, "gi");
  return escaped.replace(pat, '<mark class="hl">$1</mark>');
}

/** Safe token-based code syntax highlighter (always HTML-escapes first, zero eval). */
function highlightCode(raw, lang = "") {
  const src = String(raw ?? "");
  if ((lang || "").toLowerCase() === "json") {
    return escapeHtml(src).replace(
      /(&quot;(?:\\.|[^&])*?&quot;\s*:)|(&quot;(?:\\.|[^&])*?&quot;)|\b(true|false|null)\b|(-?\d+(?:\.\d+)?)/g,
      (m, key, str, kw, num) => {
        if (key) return `<span class="tok-key">${key}</span>`;
        if (str) return `<span class="tok-str">${str}</span>`;
        if (kw) return `<span class="tok-kw">${kw}</span>`;
        if (num) return `<span class="tok-num">${num}</span>`;
        return m;
      }
    );
  }
  const kwList =
    "def|class|import|from|return|if|elif|else|for|while|try|except|finally|with|as|const|let|var|function|async|await|export|default|interface|type|SELECT|FROM|WHERE|INSERT|INTO|UPDATE|SET|DELETE|CREATE|TABLE|public|private|static|void|new|true|false|null|None|True|False";
  const tokenRe = new RegExp(
    `(\\/\\/[^\\n]*|#[^\\n]*)|("(?:\\\\.|[^"\\\\])*"|'(?:\\\\.|[^'\\\\])*')|\\b(${kwList})\\b|\\b(\\d+(?:\\.\\d+)?)\\b`,
    "g"
  );
  let out = "";
  let last = 0;
  let m;
  while ((m = tokenRe.exec(src)) !== null) {
    out += escapeHtml(src.slice(last, m.index));
    const esc = escapeHtml(m[0]);
    if (m[1]) out += `<span class="tok-com">${esc}</span>`;
    else if (m[2]) out += `<span class="tok-str">${esc}</span>`;
    else if (m[3]) out += `<span class="tok-kw">${esc}</span>`;
    else if (m[4]) out += `<span class="tok-num">${esc}</span>`;
    last = m.index + m[0].length;
  }
  out += escapeHtml(src.slice(last));
  return out;
}

function relativeTime(tsSeconds) {
  const diff = Math.max(0, Date.now() / 1000 - tsSeconds);
  if (diff < 10) return "Just now";
  if (diff < 60) return `${Math.floor(diff)}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}d ago`;
  return new Date(tsSeconds * 1000).toLocaleDateString();
}

function exactTime(iso) {
  if (!iso) return "—";
  try { return new Date(iso).toLocaleString(); } catch { return iso; }
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function toast(message, kind = "info") {
  const stack = $("#toastStack");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.2s ease";
    setTimeout(() => el.remove(), 210);
  }, 3000);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || data.message || `Request failed (${res.status})`);
  }
  return data;
}

function applyTheme(theme) {
  const t = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  localStorage.setItem("clipvault_theme", t);
  const btn = $("#themeToggleBtn");
  if (btn) btn.textContent = t === "light" ? "☾" : "☀";
}

/* ---------- Data Loading ---------- */

async function loadHealth() {
  const data = await api("/api/health");
  state.status = data.status;
  state.stats = data.stats;
  state.hotkeysStatus = data.hotkeys || {};
  renderStats();
  renderLiveStatus();
  if (state.status && state.status.recovery_notice) {
    $("#recoveryBannerText").textContent = state.status.recovery_notice;
    $("#recoveryBanner").hidden = false;
  }
}

async function loadSettings() {
  state.settings = await api("/api/settings");
  applyTheme(state.settings.theme);
  renderLiveStatus();
  renderRetentionPill();
}

let itemsRequestId = 0;

async function loadItems(append = false) {
  const reqId = ++itemsRequestId;
  const params = new URLSearchParams();
  if (state.search.trim()) params.set("search", state.search.trim());
  if (state.category && state.category !== "all") params.set("category", state.category);
  if (state.collectionId) params.set("collection_id", state.collectionId);
  if (state.dateRange) params.set("date_range", state.dateRange);
  if (state.sort) params.set("sort", state.sort);
  if (state.tag) params.set("tag", state.tag);
  params.set("limit", String(PAGE_SIZE));
  params.set("offset", String(append ? state.items.length : 0));

  const data = await api(`/api/items?${params.toString()}`);
  if (reqId !== itemsRequestId) return;

  if (append) {
    state.items = [...state.items, ...(data.items || [])];
  } else {
    state.items = data.items || [];
    state.focusedIndex = -1;
  }
  state.totalMatching = data.total_matching ?? state.items.length;
  state.hasMore = Boolean(data.has_more);
  renderItems();
  renderFilterBanner();
  renderLoadMore();
}

/* ---------- Rendering ---------- */

function renderRetentionPill() {
  const s = state.settings;
  if (!s) return;
  const parts = [];
  if (s.retention_days > 0) parts.push(`${s.retention_days}d`);
  if (s.max_items > 0) parts.push(`max ${s.max_items}`);
  $("#retentionText").textContent = parts.length ? `Auto-clean: ${parts.join(", ")}` : "Permanent";
  const enc = s.encryption || {};
  const lockBtn = $("#vaultLockBtn");
  if (enc.enabled) {
    lockBtn.hidden = false;
    lockBtn.textContent = enc.unlocked ? "🔓 Lock Vault" : "🔒 Locked";
  } else {
    lockBtn.hidden = true;
  }
}

function renderStats() {
  const s = state.stats;
  if (!s) return;
  $("#statTotal").textContent = s.total;
  $("#statToday").textContent = s.captured_today;
  $("#statDisk").textContent = s.vault_disk_human || "0 B";

  for (const [key, count] of Object.entries(s.categories || {})) {
    const el = document.querySelector(`[data-count="${key}"]`);
    if (el) el.textContent = count;
  }

  // Collections sidebar & selectors
  const cols = s.collections || [];
  const listEl = $("#collectionsList");
  if (!cols.length) {
    listEl.innerHTML = `<div style="font-size:11px;color:var(--text-muted);padding:4px 10px">No collections yet</div>`;
  } else {
    listEl.innerHTML = cols
      .map(
        (c) => `
      <button class="nav-item ${state.collectionId === c.id ? "active" : ""}" data-col="${escapeHtml(c.id)}">
        <span class="col-dot" style="background:${escapeHtml(c.color || "#0ea5e9")}"></span>
        <span class="nav-label">${escapeHtml(c.name)}</span>
        <span class="nav-count">${c.item_count}</span>
        <span class="col-del-btn" data-del-col="${escapeHtml(c.id)}" title="Delete collection (keeps items)">✕</span>
      </button>`
      )
      .join("");
    listEl.querySelectorAll("[data-col]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const del = e.target.closest("[data-del-col]");
        if (del) {
          e.stopPropagation();
          deleteCollection(del.dataset.delCol);
          return;
        }
        const cid = btn.dataset.col;
        state.collectionId = state.collectionId === cid ? "" : cid;
        renderStats();
        loadItems();
      });
    });
  }

  const colOpts =
    `<option value="">No Collection</option>` +
    cols.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join("");
  $("#detailCollectionSelect").innerHTML = colOpts;
  $("#noteCollectionSelect").innerHTML = colOpts;
  $("#bulkCollectionSelect").innerHTML =
    `<option value="">Move to collection...</option>` +
    `<option value="__CLEAR__">Remove from collection</option>` +
    cols.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)}</option>`).join("");

  // Tags
  const tags = s.tags || [];
  const tagsSection = $("#tagsSection");
  const cloud = $("#tagCloud");
  if (!tags.length) {
    tagsSection.hidden = true;
  } else {
    tagsSection.hidden = false;
    cloud.innerHTML = tags
      .map(
        ([t, cnt]) =>
          `<button class="tag-chip ${state.tag === t ? "active" : ""}" data-tag="${escapeHtml(t)}">#${escapeHtml(t)} <span>${cnt}</span></button>`
      )
      .join("");
    cloud.querySelectorAll(".tag-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.tag = state.tag === btn.dataset.tag ? "" : btn.dataset.tag;
        renderStats();
        loadItems();
      });
    });
  }
}

function renderLiveStatus() {
  const s = state.settings || {};
  const st = state.status || {};
  const enabled = s.capture_enabled ?? st.capture_enabled ?? true;
  const privateMode = Boolean(s.private_mode ?? st.private_mode);
  const locked = st.vault_unlocked === false;

  const liveCard = $("#openDiagnosticsBtn");
  const liveLabel = $("#liveLabel");
  const liveSub = $("#liveSub");
  const toggleBtn = $("#toggleCaptureBtn");
  const privBtn = $("#privateModeBtn");

  liveCard.classList.toggle("paused", !enabled || locked);
  liveCard.classList.toggle("private", privateMode && !locked);
  toggleBtn.classList.toggle("paused", !enabled);
  privBtn.classList.toggle("active-state", privateMode);
  privBtn.textContent = privateMode ? "🕶 Private ON" : "🕶 Private";

  if (locked) {
    liveLabel.textContent = "VAULT LOCKED";
    liveSub.textContent = "Unlock to resume capture";
  } else if (privateMode) {
    liveLabel.textContent = "PRIVATE MODE";
    liveSub.textContent = "Not saving copied items";
  } else if (!enabled) {
    liveLabel.textContent = "CAPTURE PAUSED";
    liveSub.textContent = "Click Resume to save clips";
    toggleBtn.textContent = "Resume";
  } else {
    liveLabel.textContent = "LIVE CAPTURE";
    liveSub.textContent = st.last_error ? "Attention — click to inspect" : "Monitoring Windows clipboard";
    toggleBtn.textContent = "Pause";
  }

  $("#lockedState").hidden = !locked;
  $("#clipsContainer").hidden = locked;
}

function renderFilterBanner() {
  const banner = $("#filterBanner");
  const parts = [];
  if (state.category !== "all") parts.push(`Type: ${state.category}`);
  if (state.collectionId) {
    const col = (state.stats?.collections || []).find((c) => c.id === state.collectionId);
    parts.push(`Collection: ${col ? col.name : state.collectionId}`);
  }
  if (state.dateRange) parts.push(`Date: ${state.dateRange}`);
  if (state.tag) parts.push(`Tag: #${state.tag}`);
  if (state.search.trim()) parts.push(`Search: "${state.search.trim()}"`);

  if (!parts.length) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  $("#filterBannerText").textContent = `Showing ${state.items.length} of ${state.totalMatching} clip(s) · ${parts.join(" · ")}`;
}

function renderLoadMore() {
  const wrap = $("#loadMoreWrap");
  if (!state.hasMore) {
    wrap.hidden = true;
    return;
  }
  wrap.hidden = false;
  $("#loadMoreInfo").textContent = `Showing ${state.items.length} of ${state.totalMatching} clips`;
}

function badgeLabel(item) {
  if (item.category === "code") return item.language ? item.language.toUpperCase() : "CODE";
  if (item.category === "json") return "JSON";
  if (item.category === "url") return "LINK";
  if (item.category === "email") return "EMAIL";
  if (item.category === "phone") return "PHONE";
  if (item.category === "color") return "COLOR";
  if (item.category === "file_path") return "PATH";
  if (item.category === "image") return item.is_screenshot ? "SCREENSHOT" : "IMAGE";
  if (item.category === "files") {
    const files = item.files || [];
    if (files.length === 1) return files[0].is_dir ? "FOLDER" : "FILE";
    const hasDir = files.some((f) => f.is_dir);
    const hasFile = files.some((f) => !f.is_dir);
    return hasDir && !hasFile ? `${files.length} FOLDERS` : hasDir ? `${files.length} ITEMS` : `${files.length} FILES`;
  }
  return "TEXT";
}

function copyButtonLabel(item) {
  if (item.item_type === "image") return "Copy Image";
  if (item.item_type === "files") {
    const files = item.files || [];
    if (files.length === 1) return files[0].is_dir ? "Copy Folder" : "Copy File";
    return `Copy All (${files.length})`;
  }
  if (item.category === "code") return "Copy Code";
  if (item.category === "json") return "Copy JSON";
  if (item.category === "url") return "Copy Link";
  if (item.category === "email") return "Copy Email";
  if (item.category === "phone") return "Copy Phone";
  if (item.category === "color") return "Copy Color";
  if (item.category === "file_path") return "Copy Path";
  return "Copy Text";
}

function renderCardBody(item) {
  const maskEnabled = state.settings?.mask_sensitive !== false;
  const isRevealed = state.revealedIds.has(item.id);
  const q = state.search.trim();

  if (item.is_locked) {
    return `<div class="masked-box"><span>🔒 Encrypted item — unlock vault</span></div>`;
  }

  if (item.is_sensitive && maskEnabled && !isRevealed) {
    return `
      <div class="masked-box">
        <span>${escapeHtml(item.masked_preview || "••••••••••••")}</span>
        <button class="file-copy-btn" data-action="reveal-sensitive" data-id="${escapeHtml(item.id)}">Show</button>
      </div>
    `;
  }

  if (item.item_type === "image" && item.image_url) {
    const dims = item.image_width && item.image_height ? `${item.image_width}×${item.image_height}` : "";
    const ocrPreview = item.ocr_text
      ? `<div class="file-chip-path" style="margin-top:4px">OCR: ${highlightText(item.ocr_text.slice(0, 90), q)}</div>`
      : "";
    return `
      <div class="image-preview-box">
        <img src="${escapeHtml(item.thumb_url || item.image_url)}" alt="${escapeHtml(item.title)}" loading="lazy" />
        <button class="img-copy-overlay" data-action="copy" data-id="${escapeHtml(item.id)}">⧉ Copy Image</button>
      </div>
      ${dims ? `<div style="margin-top:5px;font-size:11px;color:var(--text-muted)">${escapeHtml(dims)} · ${escapeHtml(item.size_human)}</div>` : ""}
      ${ocrPreview}
    `;
  }

  if (item.item_type === "files") {
    const files = item.files || [];
    const shown = files.slice(0, 4);
    const extra = files.length - shown.length;
    return `
      <div class="file-list-preview">
        ${shown
          .map(
            (f, idx) => `
          <div class="file-chip">
            <div style="min-width:0;flex:1">
              <div class="file-chip-name">${f.is_dir ? "📁" : "📄"} ${highlightText(f.name, q)}</div>
              <div class="file-chip-path">${highlightText(f.original_path, q)}</div>
            </div>
            <span class="file-chip-meta">
              ${f.backed_up ? `<span class="mini-pill backup-pill">SAVED</span>` : ""}
              <span>${f.is_dir ? "Folder" : escapeHtml(formatBytes(f.size))}</span>
              <button class="file-copy-btn" data-action="copy-file" data-id="${escapeHtml(item.id)}" data-file-index="${idx}">Copy</button>
            </span>
          </div>`
          )
          .join("")}
        ${extra > 0 ? `<div style="font-size:10.5px;color:var(--text-muted);padding-left:4px">+${extra} more item(s) — click card to copy individually</div>` : ""}
      </div>
    `;
  }

  if (item.category === "color") {
    const val = item.content.trim();
    return `
      <div class="color-preview">
        <div class="color-swatch" style="background:${escapeHtml(val)}"></div>
        <div>
          <div class="color-code">${escapeHtml(val)}</div>
          <div style="font-size:11px;color:var(--text-muted)">Click Copy Color to reuse</div>
        </div>
      </div>
    `;
  }

  if (item.category === "url") {
    const rawUrl = item.content.trim();
    const meta = item.url_preview || {};
    const host = meta.host || rawUrl;
    const qsCount = (meta.query_keys || []).length;
    return `
      <div class="url-box">
        <div class="url-head">
          <a class="url-host" href="${escapeHtml(rawUrl)}" target="_blank" rel="noopener noreferrer" data-action="open-link">↗ ${highlightText(host, q)}</a>
          <span class="mini-pill">${meta.is_https ? "HTTPS" : escapeHtml((meta.scheme || "LINK").toUpperCase())}${qsCount ? ` · ${qsCount} param${qsCount > 1 ? "s" : ""}` : ""}</span>
        </div>
        <span class="url-full">${highlightText(rawUrl, q)}</span>
      </div>
    `;
  }

  if (item.category === "phone") {
    return `<div class="file-chip"><span class="file-chip-name">☎ ${highlightText(item.content.trim(), q)}</span><span class="mini-pill">PHONE</span></div>`;
  }

  if (item.category === "file_path") {
    return `
      <div class="file-chip">
        <div style="min-width:0;flex:1">
          <div class="file-chip-name">📂 ${highlightText(item.title, q)}</div>
          <div class="file-chip-path">${highlightText(item.content.trim(), q)}</div>
        </div>
      </div>
    `;
  }

  if (item.category === "code" || item.category === "json") {
    const snippet = item.content.slice(0, 480);
    return `<pre class="code-preview">${highlightCode(snippet, item.language || item.category)}</pre>`;
  }

  return `<p class="text-preview">${highlightText(item.content.slice(0, 480), q)}</p>`;
}

function renderItems() {
  const container = $("#clipsContainer");
  const empty = $("#emptyState");
  const locked = state.status && state.status.vault_unlocked === false;
  container.classList.toggle("list-view", state.view === "list");

  if (locked) {
    container.innerHTML = "";
    empty.hidden = true;
    return;
  }

  if (!state.items.length) {
    container.innerHTML = "";
    empty.hidden = false;
    const filtering = state.search.trim() || state.category !== "all" || state.collectionId || state.tag || state.dateRange;
    $("#emptyTitle").textContent = filtering ? "No matching clips found" : "Your ClipVault 2.0 is Ready";
    $("#emptyDesc").innerHTML = filtering
      ? "Try clearing your search or switching filters. Saved items stay safely in your local vault."
      : "Press <strong>Ctrl + C</strong> anywhere in Windows — text, code, JSON, links, phones, screenshots, or files. Everything stays private on your PC until you delete it.";
    return;
  }

  empty.hidden = true;
  const q = state.search.trim();
  container.innerHTML = state.items
    .map((item, idx) => {
      const selected = state.selectedIds.has(item.id);
      const focused = idx === state.focusedIndex;
      const tagsHtml = (item.tags || []).slice(0, 3).map((t) => `<span class="card-tag">#${escapeHtml(t)}</span>`).join("");
      const colHtml = item.collection_name
        ? `<span class="card-col-badge" style="border-color:${escapeHtml(item.collection_color || "#0ea5e9")}">${escapeHtml(item.collection_name)}</span>`
        : "";
      const sensHtml = item.is_sensitive
        ? `<span class="sens-pill" title="${escapeHtml((item.sensitive_kinds || []).join(", "))}">⚠ ${escapeHtml((item.sensitive_kinds[0] || "SECRET").replace("_", " ").toUpperCase())}</span>`
        : "";
      const sizeInfo = item.item_type === "text" ? `${item.char_count} chars` : item.size_human;

      return `
        <article class="clip-card ${item.pinned ? "pinned" : ""} ${selected ? "selected" : ""} ${focused ? "kbd-focus" : ""}" data-id="${escapeHtml(item.id)}" data-idx="${idx}" data-cat="${escapeHtml(item.category)}">
          <div class="card-head">
            <div class="card-badges">
              ${state.selectMode ? `<input type="checkbox" class="select-check" data-action="toggle-select" data-id="${escapeHtml(item.id)}" ${selected ? "checked" : ""} />` : ""}
              <span class="type-badge badge-${escapeHtml(item.category)}">${escapeHtml(badgeLabel(item))}</span>
              ${item.favorite ? `<span class="mini-pill fav-pill">♥</span>` : ""}
              ${item.pinned ? `<span class="mini-pill pin-pill">★</span>` : ""}
              ${item.ocr_text ? `<span class="mini-pill ocr-pill">OCR</span>` : ""}
              ${sensHtml}
              ${item.copy_count > 1 ? `<span class="mini-pill">×${item.copy_count}</span>` : ""}
            </div>
            <span class="card-time" title="Last copied: ${escapeHtml(exactTime(item.last_copied_at))}">${escapeHtml(relativeTime(item.last_copied_ts))}</span>
          </div>

          <div class="card-title">${highlightText(item.title, q)}</div>
          <div class="card-body">${renderCardBody(item)}</div>
          ${tagsHtml || colHtml ? `<div class="card-tags">${colHtml}${tagsHtml}</div>` : ""}

          <div class="card-foot">
            <div class="source-meta" title="${escapeHtml(item.source_title || item.source_app)}">
              <span class="source-app">${escapeHtml(item.source_app)}</span>
              <span>·</span>
              <span>${escapeHtml(sizeInfo)}</span>
            </div>
            <div class="card-actions">
              <button class="act-btn act-copy" data-action="copy" data-id="${escapeHtml(item.id)}">⧉ ${escapeHtml(copyButtonLabel(item))}</button>
              <button class="act-btn act-fav ${item.favorite ? "active" : ""}" data-action="fav" data-id="${escapeHtml(item.id)}" title="Favorite">♥</button>
              <button class="act-btn act-pin ${item.pinned ? "active" : ""}" data-action="pin" data-id="${escapeHtml(item.id)}" title="Pin">★</button>
              <button class="act-btn act-del" data-action="delete" data-id="${escapeHtml(item.id)}" title="Delete">✕</button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");

  container.querySelectorAll(".clip-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      const id = card.dataset.id;
      const btn = e.target.closest("[data-action]");
      if (btn) {
        const action = btn.dataset.action;
        if (action === "open-link") { e.stopPropagation(); return; }
        e.stopPropagation();
        if (action === "toggle-select") toggleSelect(id);
        else if (action === "reveal-sensitive") { state.revealedIds.add(id); renderItems(); }
        else if (action === "copy") copyItem(id, btn);
        else if (action === "copy-file") copyItem(id, btn, { fileIndex: Number(btn.dataset.fileIndex) });
        else if (action === "fav") toggleFavorite(id);
        else if (action === "pin") togglePin(id);
        else if (action === "delete") promptDelete(id);
        return;
      }
      if (state.selectMode) {
        toggleSelect(id);
        return;
      }
      state.focusedIndex = Number(card.dataset.idx);
      openDetailModal(id);
    });

    card.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      openContextMenu(e.clientX, e.clientY, card.dataset.id);
    });
  });

  updateBulkBar();
}

/* ---------- Multi-Select & Context Menu ---------- */

function setSelectMode(on) {
  state.selectMode = on;
  if (!on) state.selectedIds.clear();
  $("#selectModeBtn").classList.toggle("active-state", on);
  renderItems();
}

function toggleSelect(id) {
  if (state.selectedIds.has(id)) state.selectedIds.delete(id);
  else state.selectedIds.add(id);
  renderItems();
}

function updateBulkBar() {
  const bar = $("#bulkBar");
  if (!state.selectMode && state.selectedIds.size === 0) {
    bar.hidden = true;
    return;
  }
  bar.hidden = false;
  $("#bulkCount").textContent = `${state.selectedIds.size} selected`;
}

function openContextMenu(x, y, itemId) {
  const item = state.items.find((i) => i.id === itemId);
  if (!item) return;
  state.ctxItemId = itemId;
  $("#ctxCopyOcrBtn").hidden = !item.ocr_text;
  $("#ctxRevealBtn").hidden = item.item_type !== "image" && item.item_type !== "files" && item.category !== "file_path";
  const menu = $("#contextMenu");
  menu.hidden = false;
  menu.style.left = `${Math.min(window.innerWidth - 210, Math.max(8, x))}px`;
  menu.style.top = `${Math.min(window.innerHeight - 250, Math.max(8, y))}px`;
}

function hideContextMenu() {
  $("#contextMenu").hidden = true;
  state.ctxItemId = null;
}

/* ---------- Core Actions ---------- */

async function copyItem(id, btnEl = null, opts = {}) {
  try {
    const body = {};
    if (opts.fileIndex !== undefined && Number.isInteger(opts.fileIndex)) body.file_index = opts.fileIndex;
    if (opts.copyOcr) body.copy_ocr = true;
    if (typeof opts.customText === "string") body.custom_text = opts.customText;
    const res = await api(`/api/items/${id}/copy`, { method: "POST", body: JSON.stringify(body) });
    if (btnEl) {
      if (!btnEl.dataset.origLabel) btnEl.dataset.origLabel = btnEl.textContent;
      btnEl.textContent = "✓ Copied!";
      btnEl.classList.add("copied");
      clearTimeout(btnEl._copyTimer);
      btnEl._copyTimer = setTimeout(() => {
        btnEl.textContent = btnEl.dataset.origLabel;
        btnEl.classList.remove("copied");
      }, 1300);
    }
    toast(res.message || "Copied to Windows clipboard!", "success");
    await loadHealth();
    if (state.sort === "most_copied") await loadItems();
  } catch (err) {
    toast(`Copy failed: ${err.message}`, "error");
  }
}

async function togglePin(id) {
  const item = state.items.find((x) => x.id === id) || (await api(`/api/items/${id}`));
  const res = await api(`/api/items/${id}`, { method: "PATCH", body: JSON.stringify({ pinned: !item.pinned }) });
  toast(res.item.pinned ? "Pinned" : "Unpinned", "info");
  if (state.selectedId === id) $("#detailPinBtn").textContent = res.item.pinned ? "★ Unpin" : "☆ Pin";
  await Promise.all([loadItems(), loadHealth()]);
}

async function toggleFavorite(id) {
  const item = state.items.find((x) => x.id === id) || (await api(`/api/items/${id}`));
  const res = await api(`/api/items/${id}`, { method: "PATCH", body: JSON.stringify({ favorite: !item.favorite }) });
  toast(res.item.favorite ? "Added to Favorites" : "Removed from Favorites", "info");
  if (state.selectedId === id) $("#detailFavBtn").textContent = res.item.favorite ? "♥ Unfavorite" : "♡ Favorite";
  await Promise.all([loadItems(), loadHealth()]);
}

function promptDelete(id) {
  const item = state.items.find((x) => x.id === id);
  openConfirm(
    "Delete Permanently?",
    `Delete "${(item?.title || "this item").slice(0, 50)}" from ClipVault permanently?`,
    "Delete",
    async () => {
      await api(`/api/items/${id}`, { method: "DELETE" });
      state.selectedIds.delete(id);
      if (state.selectedId === id) closeModal("detailModal");
      toast("Deleted permanently", "info");
      await Promise.all([loadItems(), loadHealth()]);
    }
  );
}

async function deleteCollection(cid) {
  openConfirm(
    "Delete Collection?",
    "Remove this collection? All clips inside stay safe and permanently stored.",
    "Delete Collection",
    async () => {
      await api(`/api/collections/${cid}`, { method: "DELETE" });
      if (state.collectionId === cid) state.collectionId = "";
      toast("Collection deleted (items kept safe)", "info");
      await Promise.all([loadHealth(), loadItems()]);
    }
  );
}

async function captureNow() {
  try {
    const res = await api("/api/capture", { method: "POST" });
    if (res.captured && res.item) {
      toast(res.is_new ? `Captured: ${res.item.title}` : `Updated: ${res.item.title}`, "success");
      await Promise.all([loadItems(), loadHealth()]);
    } else {
      toast(res.message || res.error || "Nothing new to capture", res.error ? "error" : "info");
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function toggleCaptureEnabled() {
  if (!state.settings) await loadSettings();
  state.settings = await api("/api/settings", {
    method: "PATCH",
    body: JSON.stringify({ capture_enabled: !state.settings.capture_enabled }),
  });
  renderLiveStatus();
  toast(state.settings.capture_enabled ? "Capture resumed" : "Capture paused", "info");
}

async function togglePrivateMode() {
  if (!state.settings) await loadSettings();
  state.settings = await api("/api/settings", {
    method: "PATCH",
    body: JSON.stringify({ private_mode: !state.settings.private_mode }),
  });
  renderLiveStatus();
  toast(state.settings.private_mode ? "Private Mode ON — new copies won't be saved" : "Private Mode OFF", "info");
}

/* ---------- Modals ---------- */

function openModal(id) { $(`#${id}`).hidden = false; }
function closeModal(id) { $(`#${id}`).hidden = true; }

function openConfirm(title, message, okLabel, onConfirm, requiredText = "") {
  $("#confirmTitle").textContent = title;
  $("#confirmMessage").textContent = message;
  $("#confirmOkBtn").textContent = okLabel;
  state.confirmRequiredText = requiredText;
  const input = $("#confirmTypeInput");
  input.value = "";
  input.hidden = !requiredText;
  state.confirmAction = onConfirm;
  openModal("confirmModal");
}

function switchDetailTab(tab) {
  $$("[data-detail-tab]").forEach((b) => b.classList.toggle("active", b.dataset.detailTab === tab));
  $("#tabPreview").hidden = tab !== "preview";
  $("#tabOcr").hidden = tab !== "ocr";
  $("#tabAi").hidden = tab !== "ai";
  if (tab === "ocr") refreshOcrStatus();
  if (tab === "ai") refreshAiStatus();
}

function switchSettingsTab(tab) {
  $$("[data-settings-tab]").forEach((b) => b.classList.toggle("active", b.dataset.settingsTab === tab));
  $("#setTabCapture").hidden = tab !== "capture";
  $("#setTabPrivacy").hidden = tab !== "privacy";
  $("#setTabIntelligence").hidden = tab !== "intelligence";
  $("#setTabShortcuts").hidden = tab !== "shortcuts";
  $("#setTabBackup").hidden = tab !== "backup";
  if (tab === "intelligence") { refreshOcrStatus(true); refreshAiStatus(true); }
  if (tab === "backup") { loadBackups(); loadSyncStatus(); }
}

async function openDetailModal(id) {
  try {
    const item = await api(`/api/items/${id}`);
    state.selectedId = id;
    state.detailItem = item;
    state.detailTags = [...(item.tags || [])];
    state.editMode = false;

    const badge = $("#detailBadge");
    badge.textContent = badgeLabel(item);
    badge.className = `type-badge badge-${item.category}`;
    $("#detailHeading").textContent = item.title;
    $("#detailSensBadge").hidden = !item.is_sensitive;
    $("#detailTitleInput").value = item.title;
    $("#detailNoteInput").value = item.note || "";
    $("#detailCollectionSelect").value = item.collection_id || "";
    $("#detailPinBtn").textContent = item.pinned ? "★ Unpin" : "☆ Pin";
    $("#detailFavBtn").textContent = item.favorite ? "♥ Unfavorite" : "♡ Favorite";
    $("#detailRevealBtn").hidden = item.item_type !== "image" && item.item_type !== "files" && item.category !== "file_path";
    $("#detailOcrTabBtn").hidden = item.item_type !== "image";

    const copyBtn = $("#detailCopyBtn");
    copyBtn.textContent = `⧉ ${copyButtonLabel(item)}`;
    copyBtn.dataset.origLabel = copyBtn.textContent;

    renderDetailTags();
    renderDetailPreview(item);

    $("#ocrResultArea").value = item.ocr_text || "";
    $("#copyOcrBtn").disabled = !item.ocr_text;
    $("#aiResultArea").value = "";
    $("#copyAiResultBtn").disabled = true;
    $("#saveAiResultBtn").disabled = true;

    $("#detailMetaBar").innerHTML = (item.formats || []).slice(0, 8).map((f) => `<span class="mini-pill">${escapeHtml(f)}</span>`).join("");
    $("#detailFacts").innerHTML = `
      <div><span>First Saved</span><span>${escapeHtml(exactTime(item.created_at))}</span></div>
      <div><span>Last Copied</span><span>${escapeHtml(exactTime(item.last_copied_at))}</span></div>
      <div><span>Times Used</span><span>${item.copy_count}×</span></div>
      <div><span>Source</span><span>${escapeHtml(item.source_app)}</span></div>
      <div><span>Size</span><span>${escapeHtml(item.size_human)}</span></div>
      ${item.item_type === "text" ? `<div><span>Length</span><span>${item.char_count} chars · ${item.line_count} lines</span></div>` : ""}
      ${item.is_encrypted ? `<div><span>Storage</span><span>🔒 AES-256-GCM</span></div>` : ""}
    `;

    switchDetailTab("preview");
    openModal("detailModal");
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderDetailPreview(item) {
  const tools = $("#detailPreviewTools");
  const wrap = $("#detailPreviewWrap");
  const editor = $("#detailContentEditor");
  editor.hidden = true;
  wrap.hidden = false;

  const toolButtons = [];
  if (item.item_type === "text" && !item.is_locked) {
    toolButtons.push(`<button class="btn btn-secondary btn-xs" id="toggleEditContentBtn">✎ Edit Content</button>`);
    if (item.category === "json") {
      toolButtons.push(`<button class="btn btn-secondary btn-xs" id="prettyJsonBtn">Pretty JSON</button>`);
      toolButtons.push(`<button class="btn btn-secondary btn-xs" id="minifyJsonBtn">Minify JSON</button>`);
    }
  }
  tools.innerHTML = toolButtons.join("");

  if (item.is_locked) {
    wrap.innerHTML = `<div class="masked-box">🔒 Encrypted — unlock vault to inspect content.</div>`;
  } else if (item.item_type === "image" && item.image_url) {
    wrap.innerHTML = `<img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" />`;
  } else if (item.item_type === "files") {
    wrap.innerHTML = (item.files || [])
      .map(
        (f, idx) => `
      <div class="file-chip" style="margin-bottom:6px">
        <div style="min-width:0">
          <div class="file-chip-name">${f.is_dir ? "📁" : "📄"} ${escapeHtml(f.name)}</div>
          <div class="file-chip-path" style="white-space:normal;word-break:break-all">${escapeHtml(f.original_path)}</div>
        </div>
        <div class="file-chip-meta">
          ${f.exists_backup ? `<span class="mini-pill backup-pill">SAVED</span>` : ""}
          <span>${f.is_dir ? "Folder" : escapeHtml(formatBytes(f.size))}</span>
          <button class="file-copy-btn detail-file-copy" data-file-index="${idx}">⧉ Copy ${f.is_dir ? "Folder" : "File"}</button>
        </div>
      </div>`
      )
      .join("");
    wrap.querySelectorAll(".detail-file-copy").forEach((b) =>
      b.addEventListener("click", () => copyItem(item.id, b, { fileIndex: Number(b.dataset.fileIndex) }))
    );
  } else if (item.category === "color") {
    wrap.innerHTML = `<div class="color-preview" style="padding:16px"><div class="color-swatch" style="width:84px;height:84px;background:${escapeHtml(item.content.trim())}"></div><div class="color-code" style="font-size:22px">${escapeHtml(item.content.trim())}</div></div>`;
  } else if (item.category === "code" || item.category === "json") {
    wrap.innerHTML = `<pre>${highlightCode(item.content, item.language || item.category)}</pre>`;
  } else {
    wrap.innerHTML = `<pre>${escapeHtml(item.content)}</pre>`;
  }

  const editBtn = $("#toggleEditContentBtn");
  if (editBtn) {
    editBtn.addEventListener("click", () => {
      state.editMode = !state.editMode;
      editor.hidden = !state.editMode;
      wrap.hidden = state.editMode;
      if (state.editMode) editor.value = state.detailItem.content;
      editBtn.textContent = state.editMode ? "Preview Mode" : "✎ Edit Content";
    });
  }
  const prettyBtn = $("#prettyJsonBtn");
  if (prettyBtn) prettyBtn.addEventListener("click", () => formatJsonInModal("pretty"));
  const minBtn = $("#minifyJsonBtn");
  if (minBtn) minBtn.addEventListener("click", () => formatJsonInModal("minify"));
}

async function formatJsonInModal(mode) {
  if (!state.selectedId) return;
  try {
    const res = await api(`/api/items/${state.selectedId}/format-json`, {
      method: "POST",
      body: JSON.stringify({ mode }),
    });
    state.detailItem.content = res.formatted;
    $("#detailContentEditor").value = res.formatted;
    $("#detailPreviewWrap").innerHTML = `<pre>${highlightCode(res.formatted, "json")}</pre>`;
    toast(`JSON ${mode === "minify" ? "minified" : "formatted"} (click Save Changes to persist)`, "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderDetailTags() {
  const wrap = $("#detailTagsList");
  wrap.innerHTML = state.detailTags
    .map((t) => `<span class="tag-chip">#${escapeHtml(t)} <button type="button" data-rm="${escapeHtml(t)}">✕</button></span>`)
    .join("");
  wrap.querySelectorAll("button[data-rm]").forEach((b) =>
    b.addEventListener("click", () => {
      state.detailTags = state.detailTags.filter((t) => t !== b.dataset.rm);
      renderDetailTags();
    })
  );
}

/* ---------- OCR & AI ---------- */

async function refreshOcrStatus(inSettings = false) {
  const st = await api("/api/ocr/status");
  state.ocrStatus = st;
  const msg = st.available
    ? `✓ Local Tesseract ready (${st.version || st.executable})`
    : `Tesseract OCR not installed. ${st.install_hint}`;
  const el = inSettings ? $("#settingsOcrStatus") : $("#ocrEngineStatus");
  if (el) {
    el.textContent = msg;
    el.className = `subpanel-status ${st.available ? "ok" : "warn"}`;
  }
}

async function runOcr() {
  if (!state.selectedId) return;
  $("#runOcrBtn").disabled = true;
  $("#runOcrBtn").textContent = "Extracting...";
  try {
    const res = await api(`/api/items/${state.selectedId}/ocr`, { method: "POST" });
    $("#ocrResultArea").value = res.text || res.error || "";
    $("#copyOcrBtn").disabled = !res.text;
    toast(res.ok ? `Extracted ${res.char_count} characters!` : res.error, res.ok ? "success" : "error");
    await loadItems();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    $("#runOcrBtn").disabled = false;
    $("#runOcrBtn").textContent = "◰ Extract Text (Local OCR)";
  }
}

async function refreshAiStatus(inSettings = false) {
  const st = await api("/api/ai/status");
  state.aiStatus = st;
  const msg = st.available
    ? `✓ Ollama online (${st.is_local ? "Local" : "External"}) · ${st.models.length} model(s)`
    : st.error;
  const el = inSettings ? $("#settingsAiStatus") : $("#aiEngineStatus");
  if (el) {
    el.textContent = msg;
    el.className = `subpanel-status ${st.available ? "ok" : "warn"}`;
  }
  const sel = $("#aiModelSelect");
  if (sel) {
    const preferred = state.settings?.ai_model || "";
    const models = st.models || [];
    sel.innerHTML = models.length
      ? models.map((m) => `<option value="${escapeHtml(m)}" ${m === preferred ? "selected" : ""}>${escapeHtml(m)}</option>`).join("")
      : `<option value="">No local Ollama models</option>`;
  }
  $("#aiExternalConsentBox").hidden = st.is_local !== false;
}

async function runAiAction(action) {
  if (!state.selectedId) return;
  const model = $("#aiModelSelect").value;
  if (!model) {
    toast("No Ollama model available. Start Ollama and pull a model (e.g., llama3.2).", "error");
    return;
  }
  const reqId = `ai_${Date.now()}`;
  state.activeAiRequestId = reqId;
  $("#aiProgressRow").hidden = false;
  $("#aiProgressText").textContent = `Running "${action}" via ${model}...`;
  $("#aiResultArea").value = "";
  $("#copyAiResultBtn").disabled = true;
  $("#saveAiResultBtn").disabled = true;

  try {
    const res = await api("/api/ai/run", {
      method: "POST",
      body: JSON.stringify({
        item_id: state.selectedId,
        action,
        model,
        target_language: $("#aiLangInput").value || "English",
        consent: $("#aiConsentCheck").checked,
        request_id: reqId,
      }),
    });
    if (res.ok) {
      $("#aiResultArea").value = res.result || "";
      $("#copyAiResultBtn").disabled = !res.result;
      $("#saveAiResultBtn").disabled = !res.result;
      toast("AI action completed locally", "success");
    } else {
      $("#aiResultArea").value = res.error || "AI action failed.";
      toast(res.error || "AI action failed", res.status === "cancelled" ? "info" : "error");
    }
  } catch (err) {
    $("#aiResultArea").value = err.message;
    toast(err.message, "error");
  } finally {
    state.activeAiRequestId = null;
    $("#aiProgressRow").hidden = true;
  }
}

/* ---------- Settings, Backups & Sync ---------- */

async function openSettings(initialTab = "capture") {
  await loadSettings();
  const s = state.settings;
  $("#setCaptureEnabled").checked = !!s.capture_enabled;
  $("#setCaptureText").checked = !!s.capture_text;
  $("#setCaptureImages").checked = !!s.capture_images;
  $("#setCaptureFiles").checked = !!s.capture_files;
  $("#setBackupFiles").checked = !!s.backup_files;
  $("#setMaxFileMb").value = s.max_file_backup_mb || 50;
  $("#setDeduplicate").checked = !!s.deduplicate_exact;
  $("#setThemeSelect").value = s.theme || "dark";

  $("#setPrivateMode").checked = !!s.private_mode;
  $("#setMaskSensitive").checked = s.mask_sensitive !== false;
  $("#setRespectExclusions").checked = !!s.respect_password_exclusions;
  $("#setExcludedApps").value = (s.excluded_apps || []).join("\n");
  $("#setRetentionDays").value = s.retention_days || 0;
  $("#setMaxItems").value = s.max_items || 0;
  $("#setKeepPinned").checked = s.keep_pinned_on_cleanup !== false;
  $("#setKeepFavorites").checked = s.keep_favorites_on_cleanup !== false;

  $("#setOcrAuto").checked = !!s.ocr_auto_enabled;
  $("#setTesseractPath").value = s.ocr_tesseract_path || "";
  $("#setOcrLang").value = s.ocr_lang || "eng";
  $("#setAiEnabled").checked = s.ai_enabled !== false;
  $("#setAiEndpoint").value = s.ai_endpoint || "http://127.0.0.1:11434";
  $("#setAiModel").value = s.ai_model || "";
  $("#setAiAllowExternal").checked = !!s.ai_allow_external;

  $("#setHotkeysEnabled").checked = s.hotkeys_enabled !== false;
  $("#setHkOpen").value = s.hotkeys?.open_window || "Ctrl+Shift+V";
  $("#setHkSearch").value = s.hotkeys?.quick_search || "Ctrl+Shift+F";
  renderHotkeyStatuses();
  renderEncryptionStatus();

  switchSettingsTab(initialTab);
  openModal("settingsModal");
}

function renderEncryptionStatus() {
  const enc = state.settings?.encryption || {};
  $("#encryptionStatusText").textContent = !enc.available
    ? "Install 'cryptography' to enable local AES-256-GCM encryption."
    : enc.enabled
      ? `Encryption ENABLED (${enc.algorithm}) · Status: ${enc.unlocked ? "Unlocked" : "Locked"}`
      : "Disabled (plaintext local SQLite). Enable to encrypt text, notes, and OCR at rest.";
  $("#enableEncBtn").hidden = Boolean(enc.enabled);
  $("#lockEncBtn").hidden = !(enc.enabled && enc.unlocked);
  $("#disableEncBtn").hidden = !enc.enabled;
}

function renderHotkeyStatuses() {
  const map = state.hotkeysStatus || {};
  const paint = (el, key) => {
    const info = map[key];
    if (!info) { el.textContent = ""; return; }
    el.textContent = info.registered ? `✓ Registered: ${info.chord}` : info.error || "Not registered";
    el.className = `hk-status ${info.registered ? "ok" : "err"}`;
  };
  paint($("#hkOpenStatus"), "open_window");
  paint($("#hkSearchStatus"), "quick_search");
}

async function loadBackups() {
  const data = await api("/api/backups");
  const list = data.backups || [];
  const el = $("#backupsList");
  if (!list.length) {
    el.innerHTML = `<div style="font-size:11.5px;color:var(--text-muted)">No backups yet. Click above to create your first snapshot.</div>`;
    return;
  }
  el.innerHTML = list
    .map(
      (b) => `
    <div class="backup-row">
      <span><strong>${escapeHtml(b.filename)}</strong> · ${escapeHtml(formatBytes(b.size_bytes))}</span>
      ${b.filename.endsWith(".zip") ? `<button class="btn btn-secondary btn-xs" data-restore="${escapeHtml(b.filename)}">Restore</button>` : `<span class="mini-pill">${escapeHtml(b.kind)}</span>`}
    </div>`
    )
    .join("");
  el.querySelectorAll("[data-restore]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const fn = btn.dataset.restore;
      openConfirm(
        "Restore Backup?",
        `Restore "${fn}"? ClipVault takes a safety snapshot of your current database before restoring.`,
        "Restore Backup",
        async () => {
          const res = await api("/api/backups/restore", { method: "POST", body: JSON.stringify({ filename: fn }) });
          toast(`Restored ${res.item_count} item(s) cleanly!`, "success");
          await Promise.all([loadHealth(), loadItems(), loadBackups()]);
        }
      );
    })
  );
}

async function loadSyncStatus() {
  const st = await api("/api/sync/status");
  $("#syncStatusNote").textContent = st.note;
  $("#syncFacts").innerHTML = `
    <div><span>Local Device ID</span><span><code>${escapeHtml(st.local_device_id)}</code></span></div>
    <div><span>Device Name</span><span>${escapeHtml(st.local_device_name)}</span></div>
    <div><span>Protocol</span><span>v${escapeHtml(st.protocol_version)} (X25519 + AES-256-GCM)</span></div>
    <div><span>Paired Devices</span><span>${(st.registered_devices || []).length}</span></div>
    <div><span>Offline Queue</span><span>${escapeHtml(st.pending_queue_count)} pending</span></div>
    ${st.pairing_manifest_sample ? `<div><span>Sample Fingerprint</span><span><code>${escapeHtml(st.pairing_manifest_sample.fingerprint)}</code></span></div>` : ""}
  `;
}

async function openDiagnostics() {
  await loadHealth();
  const st = state.status || {};
  const stats = state.stats || {};
  $("#selfTestResult").hidden = true;
  $("#diagGrid").innerHTML = `
    <div class="diag-item"><div class="diag-item-label">Monitor</div><div class="diag-item-val">${st.monitor_running ? "RUNNING" : "STOPPED"}</div></div>
    <div class="diag-item"><div class="diag-item-label">Schema / Search</div><div class="diag-item-val">v${escapeHtml(stats.schema_version)} · ${stats.fts5_enabled ? "FTS5" : "LIKE"}</div></div>
    <div class="diag-item"><div class="diag-item-label">Windows Seq #</div><div class="diag-item-val">${escapeHtml(st.sequence_number)}</div></div>
    <div class="diag-item"><div class="diag-item-label">Session Saved / Skipped</div><div class="diag-item-val">${escapeHtml(st.session_captures)} / ${escapeHtml(st.session_skipped || 0)}</div></div>
    <div class="diag-item"><div class="diag-item-label">OCR Queue</div><div class="diag-item-val">${escapeHtml(st.ocr_queue_size || 0)}</div></div>
    <div class="diag-item"><div class="diag-item-label">Encryption</div><div class="diag-item-val">${st.encryption_enabled ? (st.vault_unlocked ? "AES-256-GCM (Unlocked)" : "LOCKED") : "Off (Plaintext)"}</div></div>
    <div class="diag-item" style="grid-column:span 2"><div class="diag-item-label">Vault Folder</div><div class="diag-item-val">${escapeHtml(st.data_dir || "—")}</div></div>
    ${st.last_error ? `<div class="diag-item" style="grid-column:span 2"><div class="diag-item-label">Last Error</div><div class="diag-item-val">${escapeHtml(st.last_error)}</div></div>` : ""}
    ${st.last_skipped_reason ? `<div class="diag-item" style="grid-column:span 2"><div class="diag-item-label">Last Privacy/Skip Notice</div><div class="diag-item-val">${escapeHtml(st.last_skipped_reason)}</div></div>` : ""}
  `;
  openModal("diagnosticsModal");
}

/* ---------- SSE ---------- */

function connectSSE() {
  if (state.eventSource) state.eventSource.close();
  const es = new EventSource("/api/events");
  state.eventSource = es;
  es.onmessage = async (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "hotkey_triggered" && msg.data?.action === "focus_search") {
        $("#searchInput").focus();
        $("#searchInput").select();
        return;
      }
      if (["item_captured", "item_updated", "item_deleted", "bulk_updated", "vault_cleared", "vault_restored", "collections_updated"].includes(msg.type)) {
        if (msg.type === "item_captured" && msg.data?.item) {
          toast(`Saved: ${msg.data.item.title}`, "success");
        }
        await Promise.all([loadItems(), loadHealth()]);
      } else if (msg.type === "settings_updated") {
        state.settings = msg.data.settings;
        applyTheme(state.settings.theme);
        renderLiveStatus();
        renderRetentionPill();
      } else if (msg.type === "security_updated") {
        await Promise.all([loadSettings(), loadHealth(), loadItems()]);
      }
    } catch {}
  };
}

/* ---------- Event Wiring ---------- */

function bindEvents() {
  // Categories
  $$("#categoryNav .nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#categoryNav .nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.category = btn.dataset.category;
      state.collectionId = "";
      loadItems();
      renderStats();
    });
  });

  // Search debounce
  let timer = null;
  $("#searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    const has = Boolean(state.search.trim());
    $("#searchClearBtn").hidden = !has;
    $("#searchHint").hidden = has;
    clearTimeout(timer);
    timer = setTimeout(() => loadItems(), 120);
  });
  $("#searchClearBtn").addEventListener("click", () => {
    $("#searchInput").value = "";
    state.search = "";
    $("#searchClearBtn").hidden = true;
    $("#searchHint").hidden = false;
    loadItems();
  });

  $("#resetFiltersBtn").addEventListener("click", () => {
    state.search = "";
    state.category = "all";
    state.collectionId = "";
    state.tag = "";
    state.dateRange = "";
    $("#searchInput").value = "";
    $("#dateFilterSelect").value = "";
    $("#searchClearBtn").hidden = true;
    $("#searchHint").hidden = false;
    $$("#categoryNav .nav-item").forEach((b) => b.classList.toggle("active", b.dataset.category === "all"));
    loadItems();
    renderStats();
  });

  $("#dateFilterSelect").addEventListener("change", (e) => { state.dateRange = e.target.value; loadItems(); });
  $("#sortSelect").addEventListener("change", (e) => { state.sort = e.target.value; loadItems(); });
  $("#loadMoreBtn").addEventListener("click", () => loadItems(true));

  const setView = (v) => {
    state.view = v;
    localStorage.setItem("clipvault_view", v);
    $("#viewGridBtn").classList.toggle("active", v === "grid");
    $("#viewListBtn").classList.toggle("active", v === "list");
    renderItems();
  };
  $("#viewGridBtn").addEventListener("click", () => setView("grid"));
  $("#viewListBtn").addEventListener("click", () => setView("list"));
  setView(state.view);

  // Topbar buttons
  $("#themeToggleBtn").addEventListener("click", async () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    applyTheme(next);
    try { state.settings = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ theme: next }) }); } catch {}
  });
  $("#privateModeBtn").addEventListener("click", togglePrivateMode);
  $("#selectModeBtn").addEventListener("click", () => setSelectMode(!state.selectMode));
  $("#captureNowBtn").addEventListener("click", captureNow);
  $("#emptyCaptureBtn").addEventListener("click", captureNow);
  $("#emptySelfTestBtn").addEventListener("click", async () => { await openDiagnostics(); $("#runSelfTestBtn").click(); });
  $("#toggleCaptureBtn").addEventListener("click", toggleCaptureEnabled);
  $("#dismissRecoveryBtn").addEventListener("click", () => ($("#recoveryBanner").hidden = true));

  // Vault lock / unlock
  $("#vaultLockBtn").addEventListener("click", async () => {
    if (state.settings?.encryption?.unlocked) {
      await api("/api/security/lock", { method: "POST" });
      toast("Vault locked", "info");
      await Promise.all([loadSettings(), loadHealth(), loadItems()]);
    }
  });
  $("#unlockVaultBtn").addEventListener("click", async () => {
    const pass = $("#unlockPassInput").value;
    try {
      await api("/api/security/unlock", { method: "POST", body: JSON.stringify({ passphrase: pass }) });
      $("#unlockPassInput").value = "";
      toast("Vault unlocked", "success");
      await Promise.all([loadSettings(), loadHealth(), loadItems()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Bulk bar
  $("#bulkSelectAllBtn").addEventListener("click", () => {
    state.items.forEach((i) => state.selectedIds.add(i.id));
    renderItems();
  });
  $("#bulkCancelBtn").addEventListener("click", () => setSelectMode(false));
  $("#bulkPinBtn").addEventListener("click", () => runBulk("pin", { value: true }));
  $("#bulkFavBtn").addEventListener("click", () => runBulk("favorite", { value: true }));
  $("#bulkCollectionSelect").addEventListener("change", (e) => {
    if (!e.target.value) return;
    runBulk("move_collection", { collection_id: e.target.value === "__CLEAR__" ? null : e.target.value });
    e.target.value = "";
  });
  $("#bulkDeleteBtn").addEventListener("click", () => {
    const ids = Array.from(state.selectedIds);
    if (!ids.length) return;
    openConfirm("Delete Selected Clips?", `Permanently delete ${ids.length} selected clip(s)?`, `Delete ${ids.length}`, async () => {
      await runBulk("delete", {});
      state.selectedIds.clear();
    });
  });

  async function runBulk(action, extra) {
    const ids = Array.from(state.selectedIds);
    if (!ids.length) { toast("Select at least one clip first.", "info"); return; }
    const res = await api("/api/items/bulk", { method: "POST", body: JSON.stringify({ ids, action, ...extra }) });
    toast(`Updated ${res.count} clip(s)`, "success");
    await Promise.all([loadItems(), loadHealth()]);
  }

  // Collections & Note modals
  $("#newCollectionBtn").addEventListener("click", () => {
    $("#colNameInput").value = "";
    $("#colDescInput").value = "";
    openModal("collectionModal");
  });
  $("#saveCollectionBtn").addEventListener("click", async () => {
    try {
      await api("/api/collections", {
        method: "POST",
        body: JSON.stringify({ name: $("#colNameInput").value, color: $("#colColorInput").value, description: $("#colDescInput").value }),
      });
      closeModal("collectionModal");
      toast("Collection created", "success");
      await loadHealth();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  $("#addNoteBtn").addEventListener("click", () => {
    $("#noteTitleInput").value = "";
    $("#noteContentInput").value = "";
    $("#noteTagsInput").value = "";
    openModal("noteModal");
  });
  $("#saveNewNoteBtn").addEventListener("click", async () => {
    const content = $("#noteContentInput").value;
    if (!content.trim()) { toast("Enter content first.", "error"); return; }
    try {
      await api("/api/items", {
        method: "POST",
        body: JSON.stringify({
          title: $("#noteTitleInput").value.trim(),
          content,
          collection_id: $("#noteCollectionSelect").value || null,
          tags: $("#noteTagsInput").value.split(",").map((t) => t.trim()).filter(Boolean),
        }),
      });
      closeModal("noteModal");
      toast("Saved permanently!", "success");
      await Promise.all([loadItems(), loadHealth()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Detail modal tabs & buttons
  $$("[data-detail-tab]").forEach((b) => b.addEventListener("click", () => switchDetailTab(b.dataset.detailTab)));
  $$("[data-settings-tab]").forEach((b) => b.addEventListener("click", () => switchSettingsTab(b.dataset.settingsTab)));

  $("#addTagBtn").addEventListener("click", () => {
    const v = $("#detailTagInput").value.trim().toLowerCase().replace(/^#/, "");
    if (v && !state.detailTags.includes(v)) { state.detailTags.push(v); renderDetailTags(); }
    $("#detailTagInput").value = "";
  });
  $("#detailSaveMetaBtn").addEventListener("click", async () => {
    if (!state.selectedId) return;
    const payload = {
      title: $("#detailTitleInput").value.trim(),
      note: $("#detailNoteInput").value,
      tags: state.detailTags,
      collection_id: $("#detailCollectionSelect").value || null,
    };
    if (state.editMode) payload.content = $("#detailContentEditor").value;
    else if (state.detailItem && state.detailItem.category === "json") payload.content = state.detailItem.content;
    const res = await api(`/api/items/${state.selectedId}`, { method: "PATCH", body: JSON.stringify(payload) });
    state.detailItem = res.item;
    $("#detailHeading").textContent = res.item.title;
    renderDetailPreview(res.item);
    toast("Changes saved", "success");
    await Promise.all([loadItems(), loadHealth()]);
  });
  $("#detailCopyBtn").addEventListener("click", (e) => state.selectedId && copyItem(state.selectedId, e.currentTarget));
  $("#detailPinBtn").addEventListener("click", () => state.selectedId && togglePin(state.selectedId));
  $("#detailFavBtn").addEventListener("click", () => state.selectedId && toggleFavorite(state.selectedId));
  $("#detailDeleteBtn").addEventListener("click", () => state.selectedId && promptDelete(state.selectedId));
  $("#detailRevealBtn").addEventListener("click", () => state.selectedId && api(`/api/items/${state.selectedId}/reveal`, { method: "POST" }).catch((e) => toast(e.message, "error")));

  // OCR & AI controls
  $("#runOcrBtn").addEventListener("click", runOcr);
  $("#copyOcrBtn").addEventListener("click", (e) => state.selectedId && copyItem(state.selectedId, e.currentTarget, { copyOcr: true }));
  $$("[data-ai-action]").forEach((b) => b.addEventListener("click", () => runAiAction(b.dataset.aiAction)));
  $("#aiCancelBtn").addEventListener("click", () => state.activeAiRequestId && api("/api/ai/cancel", { method: "POST", body: JSON.stringify({ request_id: state.activeAiRequestId }) }));
  $("#copyAiResultBtn").addEventListener("click", (e) => state.selectedId && copyItem(state.selectedId, e.currentTarget, { customText: $("#aiResultArea").value }));
  $("#saveAiResultBtn").addEventListener("click", async () => {
    const text = $("#aiResultArea").value.trim();
    if (!text) return;
    await api("/api/items", { method: "POST", body: JSON.stringify({ title: `AI Note · ${state.detailItem?.title || ""}`.slice(0, 75), content: text, tags: ["ai"] }) });
    toast("Saved AI result as a new clip", "success");
    await Promise.all([loadItems(), loadHealth()]);
  });

  // Sidebar footer & Diagnostics
  $("#openDiagnosticsBtn").addEventListener("click", openDiagnostics);
  $("#openSettingsBtn").addEventListener("click", () => openSettings("capture"));
  $("#openFolderBtn").addEventListener("click", () => api("/api/open-vault-folder", { method: "POST" }));
  $("#diagOpenFolderBtn").addEventListener("click", () => api("/api/open-vault-folder", { method: "POST" }));
  $("#diagCaptureBtn").addEventListener("click", captureNow);
  $("#runSelfTestBtn").addEventListener("click", async () => {
    const box = $("#selfTestResult");
    box.hidden = false;
    try {
      const res = await api("/api/diagnostics/self-test", { method: "POST" });
      box.className = `diag-test-result ${res.ok ? "ok" : "fail"}`;
      box.textContent = `${res.ok ? "✓ PASS:" : "✕ FAIL:"} ${res.message}`;
    } catch (err) {
      box.className = "diag-test-result fail";
      box.textContent = err.message;
    }
  });
  $("#checkIntegrityBtn").addEventListener("click", async () => {
    const box = $("#selfTestResult");
    box.hidden = false;
    const res = await api("/api/integrity");
    box.className = `diag-test-result ${res.ok ? "ok" : "fail"}`;
    box.textContent = res.ok ? `✓ SQLite integrity OK (Schema v${res.schema_version}, FTS5=${res.fts5_enabled})` : `✕ Integrity issue: ${JSON.stringify(res.integrity)}`;
  });

  // Settings Save & Security buttons
  $("#saveSettingsBtn").addEventListener("click", async () => {
    const excluded = $("#setExcludedApps").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const body = {
      capture_enabled: $("#setCaptureEnabled").checked,
      capture_text: $("#setCaptureText").checked,
      capture_images: $("#setCaptureImages").checked,
      capture_files: $("#setCaptureFiles").checked,
      backup_files: $("#setBackupFiles").checked,
      max_file_backup_mb: parseInt($("#setMaxFileMb").value, 10) || 50,
      deduplicate_exact: $("#setDeduplicate").checked,
      theme: $("#setThemeSelect").value,
      private_mode: $("#setPrivateMode").checked,
      mask_sensitive: $("#setMaskSensitive").checked,
      respect_password_exclusions: $("#setRespectExclusions").checked,
      excluded_apps: excluded,
      retention_days: parseInt($("#setRetentionDays").value, 10) || 0,
      max_items: parseInt($("#setMaxItems").value, 10) || 0,
      keep_pinned_on_cleanup: $("#setKeepPinned").checked,
      keep_favorites_on_cleanup: $("#setKeepFavorites").checked,
      ocr_auto_enabled: $("#setOcrAuto").checked,
      ocr_tesseract_path: $("#setTesseractPath").value.trim(),
      ocr_lang: $("#setOcrLang").value.trim() || "eng",
      ai_enabled: $("#setAiEnabled").checked,
      ai_endpoint: $("#setAiEndpoint").value.trim() || "http://127.0.0.1:11434",
      ai_model: $("#setAiModel").value.trim(),
      ai_allow_external: $("#setAiAllowExternal").checked,
      hotkeys_enabled: $("#setHotkeysEnabled").checked,
      hotkeys: { open_window: $("#setHkOpen").value.trim(), quick_search: $("#setHkSearch").value.trim() },
    };
    state.settings = await api("/api/settings", { method: "PATCH", body: JSON.stringify(body) });
    applyTheme(state.settings.theme);
    renderLiveStatus();
    renderRetentionPill();
    await loadHealth();
    renderHotkeyStatuses();
    toast("Settings saved", "success");
  });

  $("#runCleanupNowBtn").addEventListener("click", async () => {
    const res = await api("/api/cleanup", { method: "POST" });
    toast(`Cleanup removed ${res.deleted} item(s)`, "info");
    await Promise.all([loadItems(), loadHealth()]);
  });

  $("#enableEncBtn").addEventListener("click", async () => {
    try {
      await api("/api/security/enable", { method: "POST", body: JSON.stringify({ passphrase: $("#encPassInput").value }) });
      $("#encPassInput").value = "";
      toast("Vault encryption enabled (AES-256-GCM)", "success");
      await Promise.all([loadSettings(), loadHealth(), loadItems()]);
      renderEncryptionStatus();
    } catch (err) { toast(err.message, "error"); }
  });
  $("#lockEncBtn").addEventListener("click", async () => {
    await api("/api/security/lock", { method: "POST" });
    closeModal("settingsModal");
    await Promise.all([loadSettings(), loadHealth(), loadItems()]);
  });
  $("#disableEncBtn").addEventListener("click", async () => {
    try {
      await api("/api/security/disable", { method: "POST", body: JSON.stringify({ passphrase: $("#encPassInput").value }) });
      $("#encPassInput").value = "";
      toast("Encryption disabled and records decrypted", "info");
      await Promise.all([loadSettings(), loadHealth(), loadItems()]);
      renderEncryptionStatus();
    } catch (err) { toast(err.message, "error"); }
  });

  $("#clearUnpinnedBtn").addEventListener("click", () => {
    openConfirm("Clear Unpinned Clips?", "Deletes all unpinned items. Pinned items remain safe.", "Clear Unpinned", async () => {
      const res = await api("/api/clear-unpinned", { method: "POST" });
      toast(`Deleted ${res.deleted} unpinned clip(s)`, "info");
      await Promise.all([loadItems(), loadHealth()]);
    });
  });
  $("#clearAllDataBtn").addEventListener("click", () => {
    openConfirm("Delete ALL Vault Data?", "This permanently deletes EVERY clip, image, and backup. Type DELETE ALL to confirm.", "Wipe Everything", async () => {
      const res = await api("/api/clear-all", { method: "POST", body: JSON.stringify({ confirm: "DELETE_ALL" }) });
      toast(`Cleared ${res.deleted} item(s)`, "info");
      await Promise.all([loadItems(), loadHealth()]);
    }, "DELETE ALL");
  });

  $("#createBackupFullBtn").addEventListener("click", async () => {
    const res = await api("/api/backups", { method: "POST", body: JSON.stringify({ include_media: true }) });
    toast(`Created backup: ${res.filename}`, "success");
    loadBackups();
  });
  $("#createBackupDbBtn").addEventListener("click", async () => {
    const res = await api("/api/backups", { method: "POST", body: JSON.stringify({ include_media: false }) });
    toast(`Created DB backup: ${res.filename}`, "success");
    loadBackups();
  });
  $("#exportJsonBtn").addEventListener("click", () => { window.location.href = "/api/export"; });

  // Context menu actions
  $("#contextMenu").querySelectorAll("[data-ctx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const id = state.ctxItemId;
      const act = btn.dataset.ctx;
      hideContextMenu();
      if (!id) return;
      if (act === "copy") copyItem(id);
      else if (act === "copy-ocr") copyItem(id, null, { copyOcr: true });
      else if (act === "open") openDetailModal(id);
      else if (act === "fav") toggleFavorite(id);
      else if (act === "pin") togglePin(id);
      else if (act === "reveal") api(`/api/items/${id}/reveal`, { method: "POST" }).catch((e) => toast(e.message, "error"));
      else if (act === "delete") promptDelete(id);
    });
  });
  document.addEventListener("click", (e) => { if (!e.target.closest("#contextMenu")) hideContextMenu(); });

  // Confirm modal
  $("#confirmOkBtn").addEventListener("click", async () => {
    if (state.confirmRequiredText && $("#confirmTypeInput").value.trim() !== state.confirmRequiredText) {
      toast(`Please type "${state.confirmRequiredText}" exactly.`, "error");
      return;
    }
    const fn = state.confirmAction;
    closeModal("confirmModal");
    state.confirmAction = null;
    if (fn) {
      try { await fn(); } catch (err) { toast(err.message, "error"); }
    }
  });

  // Close handlers
  $$("[data-close]").forEach((b) => b.addEventListener("click", () => closeModal(b.dataset.close)));
  $$(".modal-backdrop").forEach((bd) => bd.addEventListener("click", (e) => { if (e.target === bd) bd.hidden = true; }));

  // Keyboard shortcuts & grid navigation
  document.addEventListener("keydown", (e) => {
    const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName);
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("#searchInput").focus();
      $("#searchInput").select();
      return;
    }
    if (e.key === "Escape") {
      hideContextMenu();
      const openModalEl = $$(".modal-backdrop").find((m) => !m.hidden);
      if (openModalEl) { openModalEl.hidden = true; return; }
      if (state.selectMode) { setSelectMode(false); return; }
      if ($("#searchInput").value) $("#searchClearBtn").click();
      return;
    }
    if (typing || $$(".modal-backdrop").some((m) => !m.hidden)) return;
    if (!state.items.length) return;

    if (["ArrowDown", "ArrowRight", "j"].includes(e.key)) {
      e.preventDefault();
      state.focusedIndex = Math.min(state.items.length - 1, state.focusedIndex + 1);
      renderItems();
      const el = $(`[data-idx="${state.focusedIndex}"]`);
      if (el) el.scrollIntoView({ block: "nearest" });
    } else if (["ArrowUp", "ArrowLeft", "k"].includes(e.key)) {
      e.preventDefault();
      state.focusedIndex = Math.max(0, state.focusedIndex <= 0 ? 0 : state.focusedIndex - 1);
      renderItems();
      const el = $(`[data-idx="${state.focusedIndex}"]`);
      if (el) el.scrollIntoView({ block: "nearest" });
    } else if (state.focusedIndex >= 0) {
      const target = state.items[state.focusedIndex];
      if (!target) return;
      if (e.key === "Enter") { e.preventDefault(); openDetailModal(target.id); }
      else if (e.key.toLowerCase() === "c") copyItem(target.id);
      else if (e.key.toLowerCase() === "f") toggleFavorite(target.id);
      else if (e.key.toLowerCase() === "p") togglePin(target.id);
      else if (e.key === "Delete") promptDelete(target.id);
    }
  });
}

/* ---------- Boot ---------- */

async function init() {
  bindEvents();
  try {
    await Promise.all([loadSettings(), loadHealth(), loadItems()]);
  } catch (err) {
    toast(`Backend error: ${err.message}`, "error");
  }
  connectSSE();
  setInterval(() => { if (state.items.length && !state.selectMode) renderItems(); }, 30000);
}

init();
