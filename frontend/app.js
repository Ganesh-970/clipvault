/* ClipVault Frontend — Real-time Permanent Windows Clipboard Vault */

const state = {
  items: [],
  stats: null,
  status: null,
  settings: null,
  category: "all",
  tag: "",
  search: "",
  sort: "newest",
  view: localStorage.getItem("clipvault_view") || "grid",
  selectedId: null,
  detailTags: [],
  flashIds: new Set(),
  eventSource: null,
  confirmAction: null,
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
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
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
    el.style.transform = "translateY(6px)";
    el.style.transition = "all 0.2s ease";
    setTimeout(() => el.remove(), 220);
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

/* ---------- Data Loading ---------- */

async function loadHealth() {
  const data = await api("/api/health");
  state.status = data.status;
  state.stats = data.stats;
  renderStats();
  renderLiveStatus();
}

async function loadSettings() {
  state.settings = await api("/api/settings");
  renderLiveStatus();
}

let itemsRequestId = 0;

async function loadItems() {
  const reqId = ++itemsRequestId;
  const params = new URLSearchParams();
  if (state.search.trim()) params.set("search", state.search.trim());
  if (state.category && state.category !== "all") params.set("category", state.category);
  if (state.sort) params.set("sort", state.sort);
  if (state.tag) params.set("tag", state.tag);
  params.set("limit", "500");

  const data = await api(`/api/items?${params.toString()}`);
  if (reqId !== itemsRequestId) return; // Ignore stale out-of-order response
  state.items = data.items || [];
  renderItems();
  renderFilterBanner();
}

/* ---------- Rendering ---------- */

function renderStats() {
  const s = state.stats;
  if (!s) return;
  $("#statTotal").textContent = s.total;
  $("#statToday").textContent = s.captured_today;
  $("#statImages").textContent = s.categories.image || 0;
  $("#statFiles").textContent = s.categories.files || 0;
  $("#statDisk").textContent = s.vault_disk_human || "0 B";

  for (const [key, count] of Object.entries(s.categories || {})) {
    const el = document.querySelector(`[data-count="${key}"]`);
    if (el) el.textContent = count;
  }

  const tags = s.tags || [];
  const tagsSection = $("#tagsSection");
  const cloud = $("#tagCloud");
  if (tags.length === 0) {
    tagsSection.hidden = true;
  } else {
    tagsSection.hidden = false;
    cloud.innerHTML = tags
      .map(
        ([tag, cnt]) =>
          `<button class="tag-chip ${state.tag === tag ? "active" : ""}" data-tag="${escapeHtml(tag)}">#${escapeHtml(tag)} <span>${cnt}</span></button>`
      )
      .join("");
    cloud.querySelectorAll(".tag-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const t = btn.dataset.tag;
        state.tag = state.tag === t ? "" : t;
        loadItems();
        renderStats();
      });
    });
  }
}

function renderLiveStatus() {
  const enabled = state.settings
    ? state.settings.capture_enabled
    : state.status
      ? state.status.capture_enabled
      : true;
  const liveCard = $("#openDiagnosticsBtn");
  const liveLabel = $("#liveLabel");
  const liveSub = $("#liveSub");
  const toggleBtn = $("#toggleCaptureBtn");

  liveCard.classList.toggle("paused", !enabled);
  toggleBtn.classList.toggle("paused", !enabled);

  if (enabled) {
    liveLabel.textContent = "LIVE CAPTURE";
    toggleBtn.textContent = "Pause";
    const err = state.status && state.status.last_error;
    liveSub.textContent = err ? "Attention needed — click to inspect" : "Monitoring Windows clipboard";
  } else {
    liveLabel.textContent = "CAPTURE PAUSED";
    toggleBtn.textContent = "Resume";
    liveSub.textContent = "Click Resume to continue saving";
  }
}

function renderFilterBanner() {
  const banner = $("#filterBanner");
  const parts = [];
  if (state.category !== "all") parts.push(`Category: ${state.category}`);
  if (state.tag) parts.push(`Tag: #${state.tag}`);
  if (state.search.trim()) parts.push(`Search: "${state.search.trim()}"`);

  if (parts.length === 0) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  $("#filterBannerText").textContent = `Showing ${state.items.length} clip(s) · ${parts.join(" · ")}`;
}

function badgeLabel(item) {
  if (item.category === "code") return item.language ? item.language.toUpperCase() : "CODE";
  if (item.category === "json") return "JSON";
  if (item.category === "url") return "LINK";
  if (item.category === "email") return "EMAIL";
  if (item.category === "color") return "COLOR";
  if (item.category === "image") return "IMAGE";
  if (item.category === "files") {
    const files = item.files || [];
    if (files.length === 1) return files[0].is_dir ? "FOLDER" : "FILE";
    const hasDir = files.some((f) => f.is_dir);
    const hasFile = files.some((f) => !f.is_dir);
    if (hasDir && !hasFile) return `${files.length} FOLDERS`;
    if (hasDir && hasFile) return `${files.length} ITEMS`;
    return `${files.length} FILES`;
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
  if (item.category === "color") return "Copy Color";
  return "Copy Text";
}

function renderCardBody(item) {
  if (item.item_type === "image" && item.image_url) {
    const dims = item.image_width && item.image_height ? `${item.image_width}×${item.image_height}` : "";
    return `
      <div class="image-preview-box">
        <img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" loading="lazy" />
        <button class="img-copy-overlay" data-action="copy" data-id="${escapeHtml(item.id)}" title="Copy this image to clipboard">
          ⧉ Copy Image
        </button>
      </div>
      ${dims ? `<div style="margin-top:6px;font-size:11px;color:var(--text-muted)">${escapeHtml(dims)} · ${escapeHtml(item.size_human)}</div>` : ""}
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
              <div class="file-chip-name" title="${escapeHtml(f.original_path)}">${f.is_dir ? "📁" : "📄"} ${escapeHtml(f.name)}</div>
              <div style="font-size:10px;color:var(--text-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;margin-top:1px">${escapeHtml(f.original_path)}</div>
            </div>
            <span class="file-chip-meta">
              ${f.backed_up ? `<span class="mini-pill backup-pill">SAVED</span>` : ""}
              <span>${f.is_dir ? "Folder" : escapeHtml(formatBytes(f.size))}</span>
              <button class="file-copy-btn" data-action="copy-file" data-id="${escapeHtml(item.id)}" data-file-index="${idx}" title="Copy this ${f.is_dir ? "folder" : "file"} to clipboard">Copy</button>
            </span>
          </div>`
          )
          .join("")}
        ${extra > 0 ? `<div style="font-size:11px;color:var(--text-muted);padding-left:4px">+${extra} more item(s) — click card to copy individually</div>` : ""}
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
          <div style="font-size:11px;color:var(--text-muted)">Click Copy to reuse color</div>
        </div>
      </div>
    `;
  }

  if (item.category === "url") {
    const rawUrl = item.content.trim();
    let host = rawUrl;
    try {
      host = new URL(rawUrl).hostname;
    } catch {}
    return `
      <div class="url-box">
        <a class="url-host" href="${escapeHtml(rawUrl)}" target="_blank" rel="noopener noreferrer" data-action="open-link" style="text-decoration:none">↗ ${escapeHtml(host)}</a>
        <span class="url-full">${escapeHtml(rawUrl)}</span>
      </div>
    `;
  }

  if (item.category === "code" || item.category === "json") {
    return `<pre class="code-preview">${escapeHtml(item.content.slice(0, 500))}</pre>`;
  }

  return `<p class="text-preview">${escapeHtml(item.content.slice(0, 500))}</p>`;
}

function renderItems() {
  const container = $("#clipsContainer");
  const empty = $("#emptyState");
  container.classList.toggle("list-view", state.view === "list");

  if (!state.items.length) {
    container.innerHTML = "";
    empty.hidden = false;
    const filtering = state.search.trim() || state.category !== "all" || state.tag;
    $("#emptyTitle").textContent = filtering ? "No matching clips found" : "Your Permanent Vault is Ready";
    $("#emptyDesc").innerHTML = filtering
      ? "Try clearing your search or switching category filters. All saved items remain safe in your vault."
      : "Press <strong>Ctrl + C</strong> anywhere in Windows — text, code, links, screenshots, or files. Every item appears here instantly and stays forever until you delete it.";
    return;
  }

  empty.hidden = true;
  container.innerHTML = state.items
    .map((item) => {
      const flash = state.flashIds.has(item.id) ? "flash-new" : "";
      const tagsHtml = (item.tags || [])
        .slice(0, 4)
        .map((t) => `<span class="card-tag">#${escapeHtml(t)}</span>`)
        .join("");
      const sizeInfo = item.item_type === "text" ? `${item.char_count} chars` : item.size_human;

      return `
        <article class="clip-card ${item.pinned ? "pinned" : ""} ${flash}" data-id="${escapeHtml(item.id)}" data-cat="${escapeHtml(item.category)}">
          <div class="card-head">
            <div class="card-badges">
              <span class="type-badge badge-${escapeHtml(item.category)}">${escapeHtml(badgeLabel(item))}</span>
              ${item.pinned ? `<span class="mini-pill pin-pill">★ PINNED</span>` : ""}
              ${item.copy_count > 1 ? `<span class="mini-pill">×${item.copy_count}</span>` : ""}
            </div>
            <span class="card-time" title="Last copied: ${escapeHtml(exactTime(item.last_copied_at))}">${escapeHtml(relativeTime(item.last_copied_ts))}</span>
          </div>

          <div class="card-title">${escapeHtml(item.title)}</div>

          <div class="card-body">
            ${renderCardBody(item)}
          </div>

          ${tagsHtml ? `<div class="card-tags">${tagsHtml}</div>` : ""}

          <div class="card-foot">
            <div class="source-meta" title="${escapeHtml(item.source_title || item.source_app)}">
              <span class="source-app">${escapeHtml(item.source_app)}</span>
              <span>·</span>
              <span>${escapeHtml(sizeInfo)}</span>
            </div>
            <div class="card-actions">
              <button class="act-btn act-copy" data-action="copy" data-id="${escapeHtml(item.id)}" title="${escapeHtml(copyButtonLabel(item))} to Windows clipboard">⧉ ${escapeHtml(copyButtonLabel(item))}</button>
              <button class="act-btn act-pin ${item.pinned ? "active" : ""}" data-action="pin" data-id="${escapeHtml(item.id)}" title="${item.pinned ? "Unpin" : "Pin"}">★</button>
              <button class="act-btn act-del" data-action="delete" data-id="${escapeHtml(item.id)}" title="Delete permanently">✕</button>
            </div>
          </div>
        </article>
      `;
    })
    .join("");

  state.flashIds.clear();

  container.querySelectorAll(".clip-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (btn) {
        const action = btn.dataset.action;
        if (action === "open-link") {
          e.stopPropagation();
          return;
        }
        e.stopPropagation();
        const id = btn.dataset.id;
        if (action === "copy") copyItem(id, btn);
        if (action === "copy-file") copyItem(id, btn, Number(btn.dataset.fileIndex));
        if (action === "pin") togglePin(id);
        if (action === "delete") promptDelete(id);
        return;
      }
      openDetailModal(card.dataset.id);
    });
  });
}

/* ---------- Actions ---------- */

async function copyItem(id, btnEl = null, fileIndex = null) {
  try {
    const opts =
      fileIndex !== null && Number.isInteger(fileIndex)
        ? { method: "POST", body: JSON.stringify({ file_index: fileIndex }) }
        : { method: "POST" };
    const res = await api(`/api/items/${id}/copy`, opts);
    if (btnEl) {
      if (!btnEl.dataset.origLabel) btnEl.dataset.origLabel = btnEl.textContent;
      btnEl.textContent = "✓ Copied!";
      btnEl.classList.add("copied");
      clearTimeout(btnEl._copyTimer);
      btnEl._copyTimer = setTimeout(() => {
        btnEl.textContent = btnEl.dataset.origLabel;
        btnEl.classList.remove("copied");
      }, 1400);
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
  if (!item) return;
  try {
    const res = await api(`/api/items/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ pinned: !item.pinned }),
    });
    toast(res.item.pinned ? "Pinned permanently" : "Unpinned", "info");
    await Promise.all([loadItems(), loadHealth()]);
    if (state.selectedId === id) {
      $("#detailPinBtn").textContent = res.item.pinned ? "★ Unpin" : "☆ Pin";
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

function promptDelete(id) {
  const item = state.items.find((x) => x.id === id);
  const label = item ? `"${item.title.slice(0, 50)}"` : "this item";
  openConfirm(
    "Delete Permanently?",
    `Are you sure you want to remove ${label} from ClipVault? Items are only deleted when you explicitly choose to delete them.`,
    "Delete Forever",
    async () => {
      await api(`/api/items/${id}`, { method: "DELETE" });
      toast("Item deleted permanently", "info");
      if (state.selectedId === id) closeModal("detailModal");
      await Promise.all([loadItems(), loadHealth()]);
    }
  );
}

async function captureNow() {
  try {
    const res = await api("/api/capture", { method: "POST" });
    if (res.captured && res.item) {
      state.flashIds.add(res.item.id);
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
  const next = !state.settings.capture_enabled;
  state.settings = await api("/api/settings", {
    method: "PATCH",
    body: JSON.stringify({ capture_enabled: next }),
  });
  renderLiveStatus();
  toast(next ? "Live Windows clipboard capture resumed" : "Capture paused", next ? "success" : "info");
}

/* ---------- Modals ---------- */

function openModal(id) {
  $(`#${id}`).hidden = false;
}

function closeModal(id) {
  $(`#${id}`).hidden = true;
}

function openConfirm(title, message, okLabel, onConfirm) {
  $("#confirmTitle").textContent = title;
  $("#confirmMessage").textContent = message;
  $("#confirmOkBtn").textContent = okLabel;
  state.confirmAction = onConfirm;
  openModal("confirmModal");
}

async function openDetailModal(id) {
  try {
    const item = await api(`/api/items/${id}`);
    state.selectedId = id;
    state.detailTags = [...(item.tags || [])];

    const badge = $("#detailBadge");
    badge.textContent = badgeLabel(item);
    badge.className = `type-badge badge-${item.category}`;
    $("#detailHeading").textContent = item.title;
    $("#detailTitleInput").value = item.title;
    $("#detailNoteInput").value = item.note || "";
    $("#detailPinBtn").textContent = item.pinned ? "★ Unpin" : "☆ Pin";
    $("#detailRevealBtn").hidden = item.item_type !== "image" && item.item_type !== "files";
    const copyBtn = $("#detailCopyBtn");
    copyBtn.textContent = `⧉ ${copyButtonLabel(item)}`;
    copyBtn.dataset.origLabel = copyBtn.textContent;

    renderDetailTags();

    const preview = $("#detailPreviewWrap");
    if (item.item_type === "image" && item.image_url) {
      preview.innerHTML = `<img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" />`;
    } else if (item.item_type === "files") {
      preview.innerHTML = (item.files || [])
        .map(
          (f, idx) => `
        <div class="file-chip" style="margin-bottom:8px">
          <div style="min-width:0">
            <div class="file-chip-name">${f.is_dir ? "📁" : "📄"} ${escapeHtml(f.name)}</div>
            <div style="font-size:11px;color:var(--text-muted);word-break:break-all;margin-top:2px">${escapeHtml(f.original_path)}</div>
            ${f.backup_note ? `<div style="font-size:10.5px;color:var(--amber);margin-top:2px">${escapeHtml(f.backup_note)}</div>` : ""}
          </div>
          <div class="file-chip-meta">
            ${f.exists_backup ? `<span class="mini-pill backup-pill">BACKED UP</span>` : ""}
            ${!f.exists_original ? `<span class="mini-pill" style="color:var(--rose)">Original Moved</span>` : ""}
            <span>${f.is_dir ? "Folder" : escapeHtml(formatBytes(f.size))}</span>
            <button class="file-copy-btn detail-file-copy" data-file-index="${idx}" title="Copy this ${f.is_dir ? "folder" : "file"} to clipboard">⧉ Copy ${f.is_dir ? "Folder" : "File"}</button>
          </div>
        </div>`
        )
        .join("");
      preview.querySelectorAll(".detail-file-copy").forEach((btn) => {
        btn.addEventListener("click", () => copyItem(id, btn, Number(btn.dataset.fileIndex)));
      });
    } else if (item.category === "color") {
      preview.innerHTML = `
        <div class="color-preview" style="padding:18px">
          <div class="color-swatch" style="width:96px;height:96px;background:${escapeHtml(item.content.trim())}"></div>
          <div class="color-code" style="font-size:24px">${escapeHtml(item.content.trim())}</div>
        </div>`;
    } else {
      preview.innerHTML = `<pre>${escapeHtml(item.content)}</pre>`;
    }

    $("#detailMetaBar").innerHTML = (item.formats || [])
      .slice(0, 8)
      .map((fmt) => `<span class="mini-pill">${escapeHtml(fmt)}</span>`)
      .join("");

    $("#detailFacts").innerHTML = `
      <div><span>First Saved</span><span>${escapeHtml(exactTime(item.created_at))}</span></div>
      <div><span>Last Copied</span><span>${escapeHtml(exactTime(item.last_copied_at))}</span></div>
      <div><span>Times Copied</span><span>${item.copy_count}×</span></div>
      <div><span>Source App</span><span>${escapeHtml(item.source_app)}</span></div>
      ${item.source_title ? `<div><span>Window</span><span style="text-align:right;max-width:170px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${escapeHtml(item.source_title)}">${escapeHtml(item.source_title)}</span></div>` : ""}
      <div><span>Size</span><span>${escapeHtml(item.size_human)}</span></div>
      ${item.item_type === "text" ? `<div><span>Length</span><span>${item.char_count} chars · ${item.line_count} lines</span></div>` : ""}
    `;

    openModal("detailModal");
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderDetailTags() {
  const wrap = $("#detailTagsList");
  wrap.innerHTML = state.detailTags
    .map(
      (tag) =>
        `<span class="tag-chip">#${escapeHtml(tag)} <button type="button" data-rm="${escapeHtml(tag)}">✕</button></span>`
    )
    .join("");
  wrap.querySelectorAll("button[data-rm]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.detailTags = state.detailTags.filter((t) => t !== btn.dataset.rm);
      renderDetailTags();
    });
  });
}

function addDetailTag() {
  const input = $("#detailTagInput");
  const clean = input.value.trim().toLowerCase().replace(/^#/, "");
  if (clean && !state.detailTags.includes(clean)) {
    state.detailTags.push(clean);
    renderDetailTags();
  }
  input.value = "";
}

async function openDiagnostics() {
  await loadHealth();
  const st = state.status || {};
  $("#selfTestResult").hidden = true;
  $("#diagGrid").innerHTML = `
    <div class="diag-item">
      <div class="diag-item-label">Monitor Status</div>
      <div class="diag-item-val" style="color:${st.monitor_running ? "var(--emerald)" : "var(--rose)"}">${st.monitor_running ? "RUNNING" : "STOPPED"}</div>
    </div>
    <div class="diag-item">
      <div class="diag-item-label">Windows Seq #</div>
      <div class="diag-item-val">${escapeHtml(st.sequence_number)}</div>
    </div>
    <div class="diag-item">
      <div class="diag-item-label">Poll Interval</div>
      <div class="diag-item-val">${escapeHtml(st.poll_interval_ms)} ms</div>
    </div>
    <div class="diag-item">
      <div class="diag-item-label">Session Captures</div>
      <div class="diag-item-val">${escapeHtml(st.session_captures)}</div>
    </div>
    <div class="diag-item">
      <div class="diag-item-label">Last Capture</div>
      <div class="diag-item-val">${escapeHtml(st.last_capture_at ? exactTime(st.last_capture_at) : "None yet")}</div>
    </div>
    <div class="diag-item">
      <div class="diag-item-label">Live SSE Clients</div>
      <div class="diag-item-val">${escapeHtml(st.sse_clients)}</div>
    </div>
    <div class="diag-item" style="grid-column:span 2">
      <div class="diag-item-label">Permanent Vault Folder</div>
      <div class="diag-item-val">${escapeHtml(st.data_dir || "—")}</div>
    </div>
    ${st.last_error ? `<div class="diag-item" style="grid-column:span 2;border-color:rgba(251,113,133,0.4)"><div class="diag-item-label">Last Error</div><div class="diag-item-val" style="color:var(--rose)">${escapeHtml(st.last_error)}</div></div>` : ""}
    ${st.last_skipped_reason ? `<div class="diag-item" style="grid-column:span 2"><div class="diag-item-label">Last Skip Notice</div><div class="diag-item-val" style="color:var(--amber)">${escapeHtml(st.last_skipped_reason)}</div></div>` : ""}
  `;
  openModal("diagnosticsModal");
}

async function runSelfTest() {
  const box = $("#selfTestResult");
  box.hidden = false;
  box.className = "diag-test-result";
  box.textContent = "Testing live Windows clipboard read/write...";
  try {
    const res = await api("/api/diagnostics/self-test", { method: "POST" });
    box.className = `diag-test-result ${res.ok ? "ok" : "fail"}`;
    box.textContent = `${res.ok ? "✓ PASS:" : "✕ FAIL:"} ${res.message}`;
    toast(res.ok ? "Windows clipboard self-test passed!" : "Self-test failed", res.ok ? "success" : "error");
  } catch (err) {
    box.className = "diag-test-result fail";
    box.textContent = `✕ FAIL: ${err.message}`;
    toast(err.message, "error");
  }
}

async function openSettings() {
  await loadSettings();
  const s = state.settings;
  $("#setCaptureEnabled").checked = !!s.capture_enabled;
  $("#setCaptureText").checked = !!s.capture_text;
  $("#setCaptureImages").checked = !!s.capture_images;
  $("#setCaptureFiles").checked = !!s.capture_files;
  $("#setBackupFiles").checked = !!s.backup_files;
  $("#setMaxFileMb").value = s.max_file_backup_mb || 50;
  $("#setDeduplicate").checked = !!s.deduplicate_exact;
  $("#setRespectExclusions").checked = !!s.respect_password_exclusions;
  openModal("settingsModal");
}

/* ---------- Live SSE Stream ---------- */

function connectSSE() {
  if (state.eventSource) state.eventSource.close();
  const es = new EventSource("/api/events");
  state.eventSource = es;

  es.onmessage = async (evt) => {
    try {
      const msg = JSON.parse(evt.data);
      if (msg.type === "item_captured" || msg.type === "item_updated") {
        if (msg.data && msg.data.item) {
          state.flashIds.add(msg.data.item.id);
          if (msg.type === "item_captured" && msg.data.reason !== "recopy") {
            toast(`Saved: ${msg.data.item.title}`, "success");
          }
        }
        await Promise.all([loadItems(), loadHealth()]);
      } else if (msg.type === "item_deleted" || msg.type === "vault_cleared") {
        await Promise.all([loadItems(), loadHealth()]);
      } else if (msg.type === "settings_updated") {
        state.settings = msg.data.settings;
        renderLiveStatus();
      } else if (msg.type === "connected") {
        state.status = msg.data;
        renderLiveStatus();
      }
    } catch {}
  };

  es.onerror = () => {
    // EventSource auto-reconnects; fallback poll covers temporary drops
  };
}

/* ---------- Event Wiring ---------- */

function bindEvents() {
  // Category navigation
  $$("#categoryNav .nav-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#categoryNav .nav-item").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.category = btn.dataset.category;
      loadItems();
    });
  });

  // Search with debounce
  let searchTimer = null;
  $("#searchInput").addEventListener("input", (e) => {
    state.search = e.target.value;
    const hasText = Boolean(state.search.trim());
    $("#searchClearBtn").hidden = !hasText;
    $("#searchHint").hidden = hasText;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadItems(), 140);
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
    state.tag = "";
    $("#searchInput").value = "";
    $("#searchClearBtn").hidden = true;
    $("#searchHint").hidden = false;
    $$("#categoryNav .nav-item").forEach((b) => b.classList.toggle("active", b.dataset.category === "all"));
    loadItems();
    renderStats();
  });

  // Sort & View
  $("#sortSelect").addEventListener("change", (e) => {
    state.sort = e.target.value;
    loadItems();
  });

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

  // Topbar actions
  $("#captureNowBtn").addEventListener("click", captureNow);
  $("#emptyCaptureBtn").addEventListener("click", captureNow);
  $("#emptySelfTestBtn").addEventListener("click", async () => {
    await openDiagnostics();
    await runSelfTest();
  });
  $("#toggleCaptureBtn").addEventListener("click", toggleCaptureEnabled);
  $("#addNoteBtn").addEventListener("click", () => {
    $("#noteTitleInput").value = "";
    $("#noteContentInput").value = "";
    $("#noteTagsInput").value = "";
    openModal("noteModal");
    $("#noteContentInput").focus();
  });

  // Save manual note
  $("#saveNewNoteBtn").addEventListener("click", async () => {
    const content = $("#noteContentInput").value;
    if (!content.trim()) {
      toast("Please enter some content first.", "error");
      return;
    }
    const tags = $("#noteTagsInput").value.split(",").map((t) => t.trim()).filter(Boolean);
    try {
      const res = await api("/api/items", {
        method: "POST",
        body: JSON.stringify({
          title: $("#noteTitleInput").value.trim(),
          content,
          tags,
        }),
      });
      closeModal("noteModal");
      state.flashIds.add(res.item.id);
      toast("Saved permanently to ClipVault!", "success");
      await Promise.all([loadItems(), loadHealth()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Sidebar footer actions
  $("#openDiagnosticsBtn").addEventListener("click", openDiagnostics);
  $("#openSettingsBtn").addEventListener("click", openSettings);
  $("#openFolderBtn").addEventListener("click", async () => {
    try {
      await api("/api/open-vault-folder", { method: "POST" });
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Diagnostics modal actions
  $("#runSelfTestBtn").addEventListener("click", runSelfTest);
  $("#diagCaptureBtn").addEventListener("click", captureNow);
  $("#diagOpenFolderBtn").addEventListener("click", () => api("/api/open-vault-folder", { method: "POST" }));
  $("#exportJsonBtn").addEventListener("click", () => {
    window.location.href = "/api/export";
    toast("Downloading vault backup JSON...", "info");
  });
  $("#clearUnpinnedBtn").addEventListener("click", () => {
    closeModal("diagnosticsModal");
    openConfirm(
      "Clear All Non-Pinned Clips?",
      "This permanently deletes every clip that is NOT pinned. All pinned clips will remain safe forever.",
      "Clear Unpinned",
      async () => {
        const res = await api("/api/clear-unpinned", { method: "POST" });
        toast(`Deleted ${res.deleted} unpinned clip(s). Pinned items kept safe.`, "info");
        await Promise.all([loadItems(), loadHealth()]);
      }
    );
  });

  // Settings save
  $("#saveSettingsBtn").addEventListener("click", async () => {
    try {
      state.settings = await api("/api/settings", {
        method: "PATCH",
        body: JSON.stringify({
          capture_enabled: $("#setCaptureEnabled").checked,
          capture_text: $("#setCaptureText").checked,
          capture_images: $("#setCaptureImages").checked,
          capture_files: $("#setCaptureFiles").checked,
          backup_files: $("#setBackupFiles").checked,
          max_file_backup_mb: parseInt($("#setMaxFileMb").value, 10) || 50,
          deduplicate_exact: $("#setDeduplicate").checked,
          respect_password_exclusions: $("#setRespectExclusions").checked,
        }),
      });
      renderLiveStatus();
      closeModal("settingsModal");
      toast("Settings saved", "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Detail modal actions
  $("#addTagBtn").addEventListener("click", addDetailTag);
  $("#detailTagInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addDetailTag();
    }
  });
  $("#detailSaveMetaBtn").addEventListener("click", async () => {
    if (!state.selectedId) return;
    try {
      const res = await api(`/api/items/${state.selectedId}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: $("#detailTitleInput").value.trim(),
          note: $("#detailNoteInput").value,
          tags: state.detailTags,
        }),
      });
      $("#detailHeading").textContent = res.item.title;
      toast("Details updated", "success");
      await Promise.all([loadItems(), loadHealth()]);
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("#detailCopyBtn").addEventListener("click", (e) => {
    if (state.selectedId) copyItem(state.selectedId, e.currentTarget);
  });
  $("#detailPinBtn").addEventListener("click", () => {
    if (state.selectedId) togglePin(state.selectedId);
  });
  $("#detailDeleteBtn").addEventListener("click", () => {
    if (state.selectedId) promptDelete(state.selectedId);
  });
  $("#detailRevealBtn").addEventListener("click", async () => {
    if (!state.selectedId) return;
    try {
      await api(`/api/items/${state.selectedId}/reveal`, { method: "POST" });
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Confirm modal
  $("#confirmOkBtn").addEventListener("click", async () => {
    const fn = state.confirmAction;
    closeModal("confirmModal");
    state.confirmAction = null;
    if (fn) {
      try {
        await fn();
      } catch (err) {
        toast(err.message, "error");
      }
    }
  });

  // Close buttons & backdrop click
  $$("[data-close]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.close));
  });
  $$(".modal-backdrop").forEach((bd) => {
    bd.addEventListener("click", (e) => {
      if (e.target === bd) bd.hidden = true;
    });
  });

  // Keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("#searchInput").focus();
      $("#searchInput").select();
    } else if (e.key === "Escape") {
      const openBackdrop = $$(".modal-backdrop").find((m) => !m.hidden);
      if (openBackdrop) {
        openBackdrop.hidden = true;
      } else if ($("#searchInput").value) {
        $("#searchClearBtn").click();
      }
    }
  });
}

/* ---------- Boot ---------- */

async function init() {
  bindEvents();
  try {
    await Promise.all([loadHealth(), loadSettings(), loadItems()]);
  } catch (err) {
    toast(`Failed to connect to ClipVault backend: ${err.message}`, "error");
  }
  connectSSE();

  // Refresh relative timestamps gently every 30s
  setInterval(() => {
    if (state.items.length) renderItems();
  }, 30000);
}

init();
