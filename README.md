# `litagent` — Autonomous Literature Search & Dual-Mode Reading Toolkit

`litagent` 是一套專為研究人員與 AI Agent 打造的**自主找文獻、解析 PDF、雙模式精讀與知識庫沉澱工具**。

- **跨領域多源檢索**：同時查詢 **OpenAlex**、**Semantic Scholar**、**arXiv**，自動依 DOI / arXiv ID / 標題去重並排序。
- **引用滾雪球（Snowballing）**：針對關鍵論文自動往回查 References、往後查 Citations。
- **付費牆務實解方**：自動下載 Open Access PDF 並驗證 `%PDF-` 標頭；閉源論文支援用 `litagent ingest` 匯入本地 PDF（並自動從 DOI 補齊 metadata）。
- **防幻覺頁碼錨點解析**：使用 `PyMuPDF` 轉出帶 `## [Page N]` 錨點的乾淨 Markdown、自動抽取圖表標題、分離參考文獻區，並可選輸出圖表頁面 PNG 供多模態模型檢視。
- **雙模式閱讀**：
  1. **Coding Agent / Subagent 模式（免額外 LLM API Key）**：產出精簡 Reading Packet，讓 Antigravity / Claude Code / Codex / Cursor 直接讀或派並行 Subagent 精讀，再寫回結構化知識庫。
  2. **LLM API 全自動模式（無人值守）**：內建零依賴 REST 客戶端，支援 OpenAI-compatible（OpenAI / OpenRouter / DeepSeek / Ollama）、Gemini、Anthropic，一條指令完成搜尋 → 篩選 → 下載 → 解析 → 精讀 → 綜述。
- **本地 Markdown / Obsidian 知識庫**：自動維護 `library.db`（SQLite）、單篇筆記 `notes/<id>.md`（含 YAML frontmatter）、總覽對比表 `INDEX.md`、綜述報告 `SYNTHESIS.md` 與 `papers.bib`。
- **零依賴模組化 HTTP API 後端（`litagent serve`）**：內建 15 個 REST 端點、跨程序寫入鎖與原子檔案發布、Host/Origin 驗證、非本機 Bearer Token 授權、SSRF 防線與 PyMuPDF 單執行緒隔離，方便接上任意前端 UI 或外部系統。

---

## 安裝

```powershell
# 在本專案目錄下以可編輯模式安裝
pip install -e .

# 確認 CLI 可用（或直接用 python -m litagent）
litagent --help
```

---

## 快速上手

### 方式 1：Coding Agent 模式（預設，免 LLM API Key）

一條指令完成「搜文獻 → 自動挑高相關 OA 論文 → 下載 PDF → 轉頁碼錨點 Markdown → 產生 Reading Packets」：

```powershell
litagent run "LLM agent autonomous scientific research" --lib ./research/ai_scientist --year-from 2023 --top 5 --mode agent
```

接著把產出的 `parsed/<paper_id>_packet.md` 交給 AI Agent 閱讀，並寫回結構化筆記：

```powershell
litagent save-note <paper_id> --lib ./research/ai_scientist --from-json note.json
```

### 方式 2：分步精準控制（最推薦搭配 Agent Skill）

```powershell
# 1. 初始化與多源搜尋
litagent init --lib ./research/demo --topic "Retrieval-Augmented Generation Evaluation"
litagent search "RAG evaluation faithfulness" --lib ./research/demo --year-from 2023 --limit 15

# 2. 查看候選清單並篩選
litagent list --lib ./research/demo --status candidate --abstract
litagent shortlist <id1> <id2> --lib ./research/demo --reason "Core benchmark"

# 3. 針對核心論文做引用滾雪球
litagent snowball <id1> --lib ./research/demo --direction both --limit 10

# 4. 下載 OA PDF（若有閉源論文，手動下載後用 ingest 匯入）
litagent fetch --lib ./research/demo --status shortlisted
litagent ingest ./my_local_pdfs/ --lib ./research/demo --parse

# 5. 解析為帶頁碼錨點的 Markdown + Reading Packet（加 --render-figures 可同步輸出圖表頁 PNG）
litagent parse --lib ./research/demo --status fetched --packet

# 6. 匯出最新總覽表與 BibTeX
litagent export --lib ./research/demo
```

### 方式 3：LLM API 全自動模式（無人值守／排程）

設定任一組環境變數即可：

```powershell
# OpenAI / OpenRouter / DeepSeek / Ollama (OpenAI-compatible)
$env:OPENAI_API_KEY = "sk-..."
# $env:OPENAI_BASE_URL = "https://openrouter.ai/api/v1"
# $env:LITAGENT_MODEL = "gpt-4o-mini"

# 或 Gemini
# $env:GEMINI_API_KEY = "..."

# 或 Anthropic
# $env:ANTHROPIC_API_KEY = "..."

litagent run "LLM agent autonomous scientific research" --lib ./research/ai_scientist --year-from 2023 --top 5 --mode api
```

選用環境變數（提升 API 配額）：
- `LITAGENT_EMAIL`：OpenAlex Polite Pool 聯絡信箱（免費提速）。
- `S2_API_KEY`：Semantic Scholar API Key（避免匿名限流）。

---

## 產出的知識庫結構

```text
research/<topic>/
├── library.db                # SQLite 文獻狀態與筆記資料庫
├── INDEX.md                  # 總覽與跨論文對比矩陣（支援 Obsidian 連結）
├── SYNTHESIS.md              # 跨論文文獻綜述（附 [paper_id, p.N] 頁碼追溯）
├── papers.bib                # 自動維護的 BibTeX 引用庫
├── raw/                      # 下載或匯入的原始 PDF
├── parsed/                   # 帶 [Page N] 錨點的全文 Markdown 與 Reading Packet
│   └── figures/<paper_id>/   # （可選）圖表頁面 PNG
└── notes/                    # 每篇獨立結構化閱讀筆記（YAML frontmatter）
```

---

## HTTP API 後端與內建 Web 工作台（`litagent serve`）

零額外第三方框架依賴，啟動後直接於 `http://127.0.0.1:8765/` 提供互動式研究工作台（支援多源搜尋、篩選狀態、一鍵下載與解析 PDF、頁碼跳轉閱讀全文、編輯結構化筆記與跨篇綜述、深淺主題切換），並同步暴露統一 JSON 格式 REST API（成功 `{"ok": true, "data": ...}`／失敗 `{"ok": false, "error": {"code": "...", "message": "...", "details": ...}}`）。

### 啟動服務

```powershell
# 本機預設啟動（127.0.0.1:8765，免 Token）
litagent serve --lib ./research/demo --host 127.0.0.1 --port 8765

# 供本機前端開發使用（指定允許的瀏覽器 Origin）
litagent serve --lib ./research/demo --cors-origin http://localhost:5173

# 內網／非本機監聽（強制要求 Bearer Token，並以 --allowed-hosts 指定合法 Host 白名單）
litagent serve --lib ./research/demo --host 0.0.0.0 --port 8765 `
  --auth-token "your-strong-secret" `
  --allowed-hosts "192.168.1.50,lit.internal"
```
也可透過環境變數 `LITAGENT_API_TOKEN` 傳入授權 Token；客戶端呼叫時於標頭帶上 `Authorization: Bearer <token>`。

### 端點一覽（所有路徑均以 `/api` 開頭）

| 類別 | Method & Path | 說明 |
|---|---|---|
| 健康與狀態 | `GET /api/health` | 服務存活與版本 |
| | `GET /api/status` | 文獻庫路徑、主題、各狀態計數、LLM API 設定狀態 |
| 文獻查詢 | `GET /api/papers` | 篩選清單（支援 `status`, `order`, `limit`<=10000, `q`） |
| | `GET /api/papers/{paper_id}` | 單篇中繼資料、筆記與 PDF／解析存在狀態 |
| 閱讀與筆記 | `PATCH /api/papers/{paper_id}/status` | 更新狀態（`shortlisted` / `rejected` / `candidate` 等）、理由與分數 |
| | `GET /api/papers/{paper_id}/parsed` | 讀取解析後全文（支援 `body_only=true|false`, `max_chars`） |
| | `POST /api/papers/{paper_id}/packet` | 產生並回傳 Agent Reading Packet |
| | `PUT /api/papers/{paper_id}/note` | 寫入結構化閱讀筆記、產出 Markdown 並同步刷新索引 |
| 工作流操作 | `POST /api/search` | 多源搜尋並去重寫入文庫（支援 `oa_only`, `year_from`, `year_to`） |
| | `POST /api/papers/{paper_id}/snowball` | 針對指定論文展開引用／參考文獻滾雪球 |
| | `POST /api/papers/{paper_id}/fetch` | 下載 OA PDF（含協定與內網 IP 防護） |
| | `POST /api/papers/{paper_id}/parse` | 單執行緒隔離執行 PyMuPDF 解析（支援 `render_figures`, `packet`） |
| 匯出與綜述 | `POST /api/export` | 重新產生 `INDEX.md` 與 `papers.bib` |
| | `GET /api/synthesis`、`PUT /api/synthesis` | 讀取／寫入 `SYNTHESIS.md`（自動正規化 LF 並更新 `INDEX.md`） |

### 部署適用邊界

- 本後端基於 Python 標準庫 `ThreadingHTTPServer` 與 SQLite，定位為**本機個人研究工具或受信任內網單機服務**；若需對公網提供服務，請前置 Nginx / Caddy 等反向代理提供 HTTPS/TLS 與流量治理。
- 執行期寫入失敗時會自動回滾資料庫並還原檔案；若還原本身失敗，系統會保留 `.litagent_bak_*` 備份檔並將紀錄寫入 `.litagent_recovery.json`。

---

## 測試

```powershell
python -m unittest discover -s tests -v
```

---

## 安裝為全局 Agent Skill

本專案附帶完整的 [`skills/lit-research/SKILL.md`](./skills/lit-research/SKILL.md)。若希望 Antigravity 或其他支援 `~/.agents/skills` 的 Agent 在任何對話中自動呼叫本工作流，只需複製該目錄：

```powershell
Copy-Item -Recurse -Force .\skills\lit-research "$env:USERPROFILE\.agents\skills\lit-research"
```
