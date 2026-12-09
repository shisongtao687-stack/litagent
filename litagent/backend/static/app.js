const STATUS_ORDER = ["all", "read", "parsed", "fetched", "shortlisted", "candidate", "rejected"];
const STATUS_LABELS = {
  all: "全部",
  read: "已精讀",
  parsed: "已解析",
  fetched: "已下載",
  shortlisted: "入選",
  candidate: "候選",
  rejected: "排除",
};

const state = {
  statusInfo: null,
  papers: [],
  selectedId: null,
  detail: null,
  activeTab: "overview",
  filterStatus: "all",
  filterOrder: "score",
  filterQ: "",
  synthesisMode: false,
  synthesisEditing: false,
  synthesisContent: "",
  noteEditing: false,
  packetText: "",
  token: sessionStorage.getItem("litagent_api_token") || "",
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeHref(url) {
  const trimmed = String(url || "").trim();
  if (/^(https?:\/\/|\.\/)/i.test(trimmed)) return trimmed;
  return "#";
}

function toast(message, kind = "info") {
  const el = document.createElement("div");
  el.className = `toast ${kind === "error" ? "toast-error" : kind === "ok" ? "toast-ok" : ""}`;
  el.textContent = message;
  $("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function api(method, path, body = undefined) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (state.token) headers["Authorization"] = `Bearer ${state.token}`;

  const res = await fetch(`/api/${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });

  let json;
  try {
    json = await res.json();
  } catch {
    throw new Error(`HTTP ${res.status}`);
  }

  if (res.status === 401) {
    $("auth-token-input").value = state.token;
    $("auth-dialog").showModal();
    throw new Error(json?.error?.message || "需要 API 授權 Token");
  }
  if (!res.ok || !json.ok) {
    throw new Error(json?.error?.message || `請求失敗 (HTTP ${res.status})`);
  }
  return json.data;
}

/* Safe lightweight Markdown renderer (HTML-escaped first) */
function renderMarkdown(md) {
  const lines = String(md || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let inList = false;
  let inTable = false;
  let inCode = false;
  let codeBuf = [];

  const formatInline = (text) => {
    let s = escapeHtml(text);
    s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
    s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, label, href) => {
      const safe = safeHref(href);
      return `<a href="${escapeHtml(safe)}" target="_blank" rel="noopener">${label}</a>`;
    });
    return s;
  };

  const closeList = () => { if (inList) { out.push("</ul>"); inList = false; } };
  const closeTable = () => { if (inTable) { out.push("</tbody></table>"); inTable = false; } };

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    const trimmed = raw.trim();

    if (trimmed.startsWith("```")) {
      closeList();
      closeTable();
      if (!inCode) {
        inCode = true;
        codeBuf = [];
      } else {
        out.push(`<pre class="code-reader">${escapeHtml(codeBuf.join("\n"))}</pre>`);
        inCode = false;
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(raw);
      continue;
    }
    if (!trimmed) {
      closeList();
      closeTable();
      continue;
    }

    // Markdown table
    if (trimmed.startsWith("|") && trimmed.endsWith("|")) {
      closeList();
      const cells = trimmed.slice(1, -1).split("|").map((c) => c.trim());
      if (!inTable) {
        const next = (lines[i + 1] || "").trim();
        if (next.startsWith("|") && /^[\|\s:\-]+$/.test(next)) {
          out.push("<table><thead><tr>" + cells.map((c) => `<th>${formatInline(c)}</th>`).join("") + "</tr></thead><tbody>");
          inTable = true;
          i++;
          continue;
        }
      } else {
        out.push("<tr>" + cells.map((c) => `<td>${formatInline(c)}</td>`).join("") + "</tr>");
        continue;
      }
    } else {
      closeTable();
    }

    if (trimmed.startsWith("### ")) {
      closeList();
      out.push(`<h3>${formatInline(trimmed.slice(4))}</h3>`);
    } else if (trimmed.startsWith("## ")) {
      closeList();
      const title = trimmed.slice(3);
      const pageMatch = title.match(/^\[Page\s+(\d+)\]$/i);
      const idAttr = pageMatch ? ` id="parsed-page-${pageMatch[1]}"` : "";
      out.push(`<h2${idAttr}>${formatInline(title)}</h2>`);
    } else if (trimmed.startsWith("# ")) {
      closeList();
      out.push(`<h1>${formatInline(trimmed.slice(2))}</h1>`);
    } else if (trimmed.startsWith("> ")) {
      closeList();
      out.push(`<blockquote>${formatInline(trimmed.slice(2))}</blockquote>`);
    } else if (/^[-*]\s+/.test(trimmed)) {
      if (!inList) { out.push("<ul>"); inList = true; }
      out.push(`<li>${formatInline(trimmed.replace(/^[-*]\s+/, ""))}</li>`);
    } else if (/^---+$/.test(trimmed)) {
      closeList();
      out.push("<hr />");
    } else {
      closeList();
      out.push(`<p>${formatInline(trimmed)}</p>`);
    }
  }
  closeList();
  closeTable();
  if (inCode) out.push(`<pre class="code-reader">${escapeHtml(codeBuf.join("\n"))}</pre>`);
  return out.join("\n");
}

function renderStatusChips() {
  const counts = state.statusInfo?.counts || {};
  const total = state.statusInfo?.total || 0;
  const bar = $("status-chips");
  bar.innerHTML = "";
  for (const key of STATUS_ORDER) {
    const count = key === "all" ? total : (counts[key] || 0);
    if (key !== "all" && count === 0 && state.filterStatus !== key) continue;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `chip ${state.filterStatus === key ? "active" : ""}`;
    btn.textContent = `${STATUS_LABELS[key]} (${count})`;
    btn.addEventListener("click", () => {
      state.filterStatus = key;
      renderStatusChips();
      loadPapers();
    });
    bar.appendChild(btn);
  }
}

function renderPaperList() {
  const container = $("paper-list");
  if (!state.papers.length) {
    container.innerHTML = `<div class="empty-state"><p>目前篩選條件下沒有文獻。</p></div>`;
    return;
  }
  container.innerHTML = state.papers.map((p) => {
    const active = p.paper_id === state.selectedId ? "active" : "";
    const authors = (p.authors || []).slice(0, 2).join(", ") + ((p.authors || []).length > 2 ? " et al." : "");
    const oaTag = (p.pdf_url || p.local_pdf_path) ? `<span class="badge badge-muted">OA PDF</span>` : "";
    const scoreStr = typeof p.relevance_score === "number" ? `score ${p.relevance_score.toFixed(1)}` : "";
    return `
      <button type="button" class="paper-card ${active}" data-id="${escapeHtml(p.paper_id)}">
        <div class="paper-card-top">
          <span class="status-pill status-${escapeHtml(p.status)}">${escapeHtml(STATUS_LABELS[p.status] || p.status)}</span>
          ${oaTag}
        </div>
        <h3 class="paper-card-title">${escapeHtml(p.title)}</h3>
        <div class="paper-card-meta">
          <span>${escapeHtml(p.year || "n.d.")}</span>
          <span>引用 ${escapeHtml(p.citation_count)}</span>
          ${scoreStr ? `<span>${escapeHtml(scoreStr)}</span>` : ""}
          ${authors ? `<span>${escapeHtml(authors)}</span>` : ""}
        </div>
      </button>
    `;
  }).join("");

  container.querySelectorAll(".paper-card").forEach((el) => {
    el.addEventListener("click", () => selectPaper(el.dataset.id));
  });
}

function renderDetail() {
  if (state.synthesisMode) {
    $("empty-state").classList.add("hidden");
    $("paper-workspace").classList.add("hidden");
    $("synthesis-workspace").classList.remove("hidden");
    return;
  }
  $("synthesis-workspace").classList.add("hidden");
  if (!state.detail) {
    $("empty-state").classList.remove("hidden");
    $("paper-workspace").classList.add("hidden");
    return;
  }

  $("empty-state").classList.add("hidden");
  $("paper-workspace").classList.remove("hidden");

  const { paper, note, has_pdf, has_parsed } = state.detail;
  const pill = $("detail-status-pill");
  pill.className = `status-pill status-${paper.status}`;
  pill.textContent = STATUS_LABELS[paper.status] || paper.status;

  $("detail-id").textContent = paper.paper_id;
  $("detail-year-venue").textContent = [paper.year || "n.d.", paper.venue || ""].filter(Boolean).join(" · ");
  $("detail-cites").textContent = `引用 ${paper.citation_count}`;
  $("detail-title").textContent = paper.title;
  $("detail-authors").textContent = (paper.authors || []).join(", ") || "Unknown authors";

  const links = [];
  if (paper.url) links.push(`<a href="${escapeHtml(safeHref(paper.url))}" target="_blank" rel="noopener">論文頁面 ↗</a>`);
  if (paper.doi) links.push(`<a href="https://doi.org/${encodeURIComponent(paper.doi)}" target="_blank" rel="noopener">DOI: ${escapeHtml(paper.doi)} ↗</a>`);
  if (paper.arxiv_id) links.push(`<a href="https://arxiv.org/abs/${encodeURIComponent(paper.arxiv_id)}" target="_blank" rel="noopener">arXiv:${escapeHtml(paper.arxiv_id)} ↗</a>`);
  if (paper.pdf_url) links.push(`<a href="${escapeHtml(safeHref(paper.pdf_url))}" target="_blank" rel="noopener">OA PDF ↗</a>`);
  $("detail-links").innerHTML = links.join("");

  $("detail-flags").innerHTML = `
    <span class="badge ${has_pdf ? "status-read" : "badge-muted"}">${has_pdf ? "✓ 本地 PDF" : "未下載 PDF"}</span>
    <span class="badge ${has_parsed ? "status-parsed" : "badge-muted"}">${has_parsed ? `✓ 已解析 (${paper.page_count} 頁)` : "未解析"}</span>
  `;
  $("detail-abstract").textContent = paper.abstract || "（無摘要）";

  $("status-select").value = paper.status;
  $("status-score").value = paper.relevance_score ?? "";
  $("status-reason").value = paper.screen_reason || "";

  renderNote(note);
  setActiveTab(state.activeTab);
}

function renderNote(note) {
  const view = $("note-view");
  const form = $("note-form");
  const toggleBtn = $("btn-toggle-note-edit");

  if (state.noteEditing) {
    view.classList.add("hidden");
    form.classList.remove("hidden");
    toggleBtn.textContent = "檢視筆記";
    $("note-rating").value = note?.rating ?? 4;
    $("note-domain").value = note?.domain || "";
    $("note-problem-tag").value = note?.problem || "";
    $("note-tech").value = (note?.technology || []).join(", ");
    $("note-method-tags").value = (note?.method || []).join(", ");
    $("note-tags").value = (note?.tags || []).join(", ");
    $("note-reader").value = note?.reader_model || "human-web-ui";
    $("note-tldr").value = note?.tldr || "";
    $("note-problem").value = note?.research_problem || "";
    $("note-method").value = note?.methodology || "";
    $("note-setup").value = note?.datasets_or_setup || "";
    $("note-findings").value = (note?.key_findings || []).join("\n");
    $("note-limitations").value = (note?.limitations || []).join("\n");
    $("note-quotes").value = (note?.notable_quotes || []).join("\n");
    $("note-relevance").value = note?.relevance_to_topic || "";
    return;
  }

  form.classList.add("hidden");
  view.classList.remove("hidden");
  toggleBtn.textContent = note ? "編輯筆記" : "+ 新增筆記";

  if (!note) {
    $("note-meta").textContent = "尚未建立結構化閱讀筆記";
    view.innerHTML = `<div class="card"><p class="meta-text">這篇論文還沒有筆記。點擊右上角「+ 新增筆記」手動撰寫，或在「Agent 閱讀包」複製給 AI Agent 精讀後寫回。</p></div>`;
    return;
  }

  const stars = "★".repeat(Math.max(0, Math.min(5, note.rating || 0))) + "☆".repeat(Math.max(0, 5 - (note.rating || 0)));
  $("note-meta").textContent = `${stars} · 閱讀者：${note.reader_model || "agent"} · 更新於 ${note.created_at || ""}`;

  const section = (title, content) =>
    content ? `<div class="card note-section"><h4>${escapeHtml(title)}</h4><p class="prose-block">${escapeHtml(content)}</p></div>` : "";
  const listSection = (title, items) =>
    items && items.length
      ? `<div class="card note-section"><h4>${escapeHtml(title)}</h4><ul>${items.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul></div>`
      : "";
  const quoteSection = (items) =>
    items && items.length
      ? `<div class="card note-section"><h4>原文引文與頁碼錨點</h4>${items.map((q) => `<blockquote class="quote-box">${escapeHtml(q)}</blockquote>`).join("")}</div>`
      : "";
  const tagsHtml = (note.tags || []).length
    ? `<div class="chip-bar">${note.tags.map((t) => `<span class="badge badge-accent">#${escapeHtml(t)}</span>`).join("")}</div>`
    : "";

  const taxonomyCard =
    note.domain || note.problem || (note.technology || []).length || (note.method || []).length
      ? `<div class="card note-section"><h4>四維分類（Zotero 歸檔維度）</h4><ul>
          <li><strong>領域 (Domain)：</strong>${escapeHtml(note.domain || "—")}</li>
          <li><strong>解決問題 (Problem)：</strong>${escapeHtml(note.problem || "—")}</li>
          <li><strong>關鍵技術 (Technology)：</strong>${escapeHtml((note.technology || []).join(", ") || "—")}</li>
          <li><strong>具體方法 (Method)：</strong>${escapeHtml((note.method || []).join(", ") || "—")}</li>
        </ul></div>`
      : "";

  view.innerHTML = [
    tagsHtml,
    taxonomyCard,
    section("TL;DR", note.tldr),
    section("研究問題 (Research Problem)", note.research_problem),
    section("方法論 (Methodology)", note.methodology),
    section("資料集與實驗設定", note.datasets_or_setup),
    listSection("主要發現 (Key Findings)", note.key_findings),
    listSection("限制與風險 (Limitations)", note.limitations),
    quoteSection(note.notable_quotes),
    section("與主題關聯", note.relevance_to_topic),
  ].join("");
}

function setActiveTab(tab) {
  state.activeTab = tab;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
  if (tab === "parsed" && state.detail?.has_parsed) {
    loadParsedText();
  }
}

async function loadStatus() {
  const [health, status] = await Promise.all([api("GET", "health"), api("GET", "status")]);
  state.statusInfo = status;
  $("version-badge").textContent = `v${health.version}`;
  $("total-badge").textContent = `${status.total} 篇`;
  $("topic-label").textContent = status.topic || status.library;
  renderStatusChips();
}

async function loadPapers() {
  const params = new URLSearchParams({ order: state.filterOrder, limit: "200" });
  if (state.filterStatus !== "all") params.set("status", state.filterStatus);
  if (state.filterQ.trim()) params.set("q", state.filterQ.trim());
  const data = await api("GET", `papers?${params.toString()}`);
  state.papers = data.papers || [];
  renderPaperList();
  if (!state.selectedId && state.papers.length && !state.synthesisMode) {
    await selectPaper(state.papers[0].paper_id);
  }
}

async function selectPaper(paperId) {
  state.synthesisMode = false;
  state.selectedId = paperId;
  state.noteEditing = false;
  state.packetText = "";
  $("packet-content").textContent = "點擊上方「產生／重新整理閱讀包」載入最新閱讀包。";
  $("packet-path").textContent = "";
  renderPaperList();
  try {
    state.detail = await api("GET", `papers/${encodeURIComponent(paperId)}`);
    renderDetail();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function loadParsedText() {
  if (!state.selectedId) return;
  const bodyOnly = $("parsed-body-only").checked ? "true" : "false";
  $("parsed-content").innerHTML = `<p class="meta-text">讀取解析全文中…</p>`;
  $("page-jumps").innerHTML = "";
  try {
    const data = await api("GET", `papers/${encodeURIComponent(state.selectedId)}/parsed?body_only=${bodyOnly}&max_chars=120000`);
    const text = data.content || "";
    $("parsed-stats").textContent = `${text.length.toLocaleString()} 字元`;
    $("parsed-content").innerHTML = renderMarkdown(text);

    const pages = [...text.matchAll(/^## \[Page (\d+)\]/gm)].map((m) => m[1]);
    $("page-jumps").innerHTML = pages.map((n) => `<button type="button" class="page-jump-btn" data-page="${n}">p.${n}</button>`).join("");
    $("page-jumps").querySelectorAll(".page-jump-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = $(`parsed-page-${btn.dataset.page}`);
        if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  } catch (err) {
    $("parsed-content").innerHTML = `<p class="meta-text">${escapeHtml(err.message)}</p>`;
  }
}

async function openSynthesis() {
  state.synthesisMode = true;
  state.synthesisEditing = false;
  renderDetail();
  try {
    const data = await api("GET", "synthesis");
    state.synthesisContent = data.content || "";
  } catch {
    state.synthesisContent = "";
  }
  renderSynthesis();
}

function renderSynthesis() {
  const preview = $("synthesis-preview");
  const form = $("synthesis-form");
  const modeBtn = $("btn-syn-mode");
  if (state.synthesisEditing) {
    preview.classList.add("hidden");
    form.classList.remove("hidden");
    $("synthesis-editor").value = state.synthesisContent;
    modeBtn.textContent = "預覽 Markdown";
  } else {
    form.classList.add("hidden");
    preview.classList.remove("hidden");
    modeBtn.textContent = "編輯 Markdown";
    preview.innerHTML = state.synthesisContent
      ? renderMarkdown(state.synthesisContent)
      : `<p class="meta-text">目前尚未建立 <code>SYNTHESIS.md</code>，點擊右上角「編輯 Markdown」開始撰寫。</p>`;
  }
}

async function refreshAll() {
  await loadStatus();
  await loadPapers();
  if (state.selectedId && !state.synthesisMode) {
    state.detail = await api("GET", `papers/${encodeURIComponent(state.selectedId)}`);
    renderDetail();
  }
}

function bindEvents() {
  let qTimer = null;
  $("filter-q").addEventListener("input", (e) => {
    state.filterQ = e.target.value;
    clearTimeout(qTimer);
    qTimer = setTimeout(loadPapers, 180);
  });

  $("filter-order").addEventListener("change", (e) => {
    state.filterOrder = e.target.value;
    loadPapers();
  });

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab));
  });

  // Status updates
  const submitStatus = async (status, reason, scoreRaw) => {
    if (!state.selectedId) return;
    const payload = { status };
    if (reason !== undefined && reason !== "") payload.reason = reason;
    if (scoreRaw !== undefined && scoreRaw !== "") payload.score = Number(scoreRaw);
    try {
      state.detail = await api("PATCH", `papers/${encodeURIComponent(state.selectedId)}/status`, payload);
      await loadStatus();
      await loadPapers();
      renderDetail();
      toast(`已更新狀態為 ${status}`, "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  };

  $("status-form").addEventListener("submit", (e) => {
    e.preventDefault();
    submitStatus($("status-select").value, $("status-reason").value.trim(), $("status-score").value);
  });
  $("btn-quick-shortlist").addEventListener("click", () => submitStatus("shortlisted", $("status-reason").value.trim() || "Shortlisted via Web UI"));
  $("btn-quick-reject").addEventListener("click", () => submitStatus("rejected", $("status-reason").value.trim() || "Rejected via Web UI"));

  // Pipeline buttons
  $("btn-fetch").addEventListener("click", async () => {
    if (!state.selectedId) return;
    const btn = $("btn-fetch");
    btn.disabled = true;
    btn.textContent = "下載中…";
    try {
      state.detail = await api("POST", `papers/${encodeURIComponent(state.selectedId)}/fetch`, {});
      await loadStatus();
      await loadPapers();
      renderDetail();
      toast("PDF 下載成功", "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "下載 PDF";
    }
  });

  $("btn-parse").addEventListener("click", async () => {
    if (!state.selectedId) return;
    const btn = $("btn-parse");
    btn.disabled = true;
    btn.textContent = "解析中…";
    try {
      const data = await api("POST", `papers/${encodeURIComponent(state.selectedId)}/parse`, {
        render_figures: $("opt-render-figures").checked,
        packet: $("opt-gen-packet").checked,
      });
      state.detail = { paper: data.paper, note: data.note, has_pdf: data.has_pdf, has_parsed: data.has_parsed };
      if (data.content) {
        state.packetText = data.content;
        $("packet-content").textContent = data.content;
        $("packet-path").textContent = data.packet_path || "";
      }
      await loadStatus();
      await loadPapers();
      renderDetail();
      toast(`解析完成（${data.paper.page_count} 頁）`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "解析全文";
    }
  });

  $("btn-snowball").addEventListener("click", async () => {
    if (!state.selectedId) return;
    const btn = $("btn-snowball");
    btn.disabled = true;
    btn.textContent = "追蹤中…";
    try {
      const data = await api("POST", `papers/${encodeURIComponent(state.selectedId)}/snowball`, {
        direction: $("snowball-dir").value,
        limit: Number($("snowball-limit").value) || 8,
      });
      await loadStatus();
      await loadPapers();
      const warnSuffix = data.warnings?.length ? `（警告：${data.warnings.join("; ")}）` : "";
      toast(`引用滾雪球完成：新增 ${data.newly_added} 篇（共 ${data.papers.length} 篇）${warnSuffix}`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "展開引用";
    }
  });

  // Note editing
  $("btn-toggle-note-edit").addEventListener("click", () => {
    state.noteEditing = !state.noteEditing;
    renderNote(state.detail?.note);
  });
  $("btn-cancel-note").addEventListener("click", () => {
    state.noteEditing = false;
    renderNote(state.detail?.note);
  });
  $("note-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!state.selectedId) return;
    const lines = (val) => val.split("\n").map((s) => s.trim()).filter(Boolean);
    const tags = $("note-tags").value.split(",").map((s) => s.trim()).filter(Boolean);
    const csv = (val) => val.split(",").map((s) => s.trim()).filter(Boolean);
    const payload = {
      tldr: $("note-tldr").value.trim(),
      domain: $("note-domain").value.trim(),
      problem: $("note-problem-tag").value.trim(),
      technology: csv($("note-tech").value),
      method: csv($("note-method-tags").value),
      research_problem: $("note-problem").value.trim(),
      methodology: $("note-method").value.trim(),
      datasets_or_setup: $("note-setup").value.trim(),
      key_findings: lines($("note-findings").value),
      limitations: lines($("note-limitations").value),
      notable_quotes: lines($("note-quotes").value),
      relevance_to_topic: $("note-relevance").value.trim(),
      tags,
      rating: Number($("note-rating").value) || 0,
      reader_model: $("note-reader").value.trim() || "human-web-ui",
    };
    try {
      state.detail = await api("PUT", `papers/${encodeURIComponent(state.selectedId)}/note`, payload);
      state.noteEditing = false;
      await loadStatus();
      await loadPapers();
      renderDetail();
      toast("筆記已儲存並同步更新 INDEX.md 與 papers.bib", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Parsed & Packet
  $("parsed-body-only").addEventListener("change", loadParsedText);
  $("btn-reload-parsed").addEventListener("click", loadParsedText);

  $("btn-build-packet").addEventListener("click", async () => {
    if (!state.selectedId) return;
    try {
      const data = await api("POST", `papers/${encodeURIComponent(state.selectedId)}/packet`, {});
      state.packetText = data.content || "";
      $("packet-content").textContent = state.packetText;
      $("packet-path").textContent = data.packet_path || "";
      toast("閱讀包已產生", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  });
  $("btn-copy-packet").addEventListener("click", async () => {
    if (!state.packetText) {
      toast("請先產生閱讀包", "error");
      return;
    }
    try {
      await navigator.clipboard.writeText(state.packetText);
      toast("已複製閱讀包到剪貼簿", "ok");
    } catch {
      toast("剪貼簿權限受限，請手動選取複製", "error");
    }
  });

  // Synthesis
  $("btn-toggle-synthesis").addEventListener("click", openSynthesis);
  $("btn-syn-close").addEventListener("click", () => {
    state.synthesisMode = false;
    renderDetail();
  });
  $("btn-syn-mode").addEventListener("click", () => {
    state.synthesisEditing = !state.synthesisEditing;
    renderSynthesis();
  });
  $("btn-syn-cancel").addEventListener("click", () => {
    state.synthesisEditing = false;
    renderSynthesis();
  });
  $("synthesis-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const data = await api("PUT", "synthesis", { content: $("synthesis-editor").value });
      state.synthesisContent = data.content || "";
      state.synthesisEditing = false;
      renderSynthesis();
      toast("已儲存 SYNTHESIS.md", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Export
  $("btn-export").addEventListener("click", async () => {
    try {
      await api("POST", "export", {});
      toast("已重新產生 INDEX.md 與 papers.bib", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Zotero Sync
  $("btn-zotero-sync").addEventListener("click", async () => {
    const btn = $("btn-zotero-sync");
    btn.disabled = true;
    btn.textContent = "同步中…";
    try {
      const data = await api("POST", "zotero/sync", { mode: "auto" });
      toast(`Zotero 同步完成（${data.channel}，處理 ${data.total_selected} 篇）`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "同步 Zotero";
    }
  });

  // Academic Search Modal
  $("btn-open-search").addEventListener("click", () => $("search-dialog").showModal());
  $("btn-close-search").addEventListener("click", () => $("search-dialog").close());
  $("btn-cancel-search").addEventListener("click", () => $("search-dialog").close());
  $("search-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const sources = [...document.querySelectorAll('input[name="source"]:checked')].map((i) => i.value);
    if (!sources.length) {
      toast("請至少勾選一個資料來源", "error");
      return;
    }
    const payload = {
      query: $("search-query").value.trim(),
      sources,
      limit: Number($("search-limit").value) || 10,
      oa_only: $("search-oa-only").checked,
    };
    const yf = $("search-year-from").value.trim();
    const yt = $("search-year-to").value.trim();
    if (yf) payload.year_from = Number(yf);
    if (yt) payload.year_to = Number(yt);

    const btn = $("btn-run-search");
    btn.disabled = true;
    btn.textContent = "搜尋中…";
    try {
      const data = await api("POST", "search", payload);
      $("search-dialog").close();
      state.filterStatus = "all";
      await refreshAll();
      if (data.papers?.length) await selectPaper(data.papers[0].paper_id);
      const warnSuffix = data.warnings?.length ? `（${data.warnings.join("; ")}）` : "";
      toast(`搜尋完成：取得 ${data.papers.length} 篇（新增 ${data.newly_added} 篇）${warnSuffix}`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "開始搜尋並寫入文庫";
    }
  });

  // Auth Token Modal
  $("btn-auth").addEventListener("click", () => {
    $("auth-token-input").value = state.token;
    $("auth-dialog").showModal();
  });
  $("btn-close-auth").addEventListener("click", () => $("auth-dialog").close());
  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    state.token = $("auth-token-input").value.trim();
    if (state.token) sessionStorage.setItem("litagent_api_token", state.token);
    else sessionStorage.removeItem("litagent_api_token");
    $("auth-dialog").close();
    try {
      await refreshAll();
      toast("已更新授權設定", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // Theme Toggle
  const savedTheme = localStorage.getItem("litagent_theme") || "light";
  if (savedTheme === "dark") {
    document.documentElement.dataset.theme = "dark";
    $("btn-theme").textContent = "淺色";
  }
  $("btn-theme").addEventListener("click", () => {
    const isDark = document.documentElement.dataset.theme === "dark";
    document.documentElement.dataset.theme = isDark ? "light" : "dark";
    localStorage.setItem("litagent_theme", isDark ? "light" : "dark");
    $("btn-theme").textContent = isDark ? "深色" : "淺色";
  });
}

async function init() {
  bindEvents();
  try {
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

init();
