# `litagent` — Autonomous Literature Search & Dual-Mode Reading Toolkit

`litagent` 是一套專為研究人員與 AI Agent 打造的**自主找文獻、解析 PDF、雙模式精讀與知識庫沉澱工具**。

- **跨領域多源檢索**：同時查詢 **OpenAlex**、**Semantic Scholar**、**arXiv**，自動依 DOI / arXiv ID / 標題去重並排序。
- **引用滾雪球（Snowballing）**：針對關鍵論文自動往回查 References、往後查 Citations。
- **付費牆務實解方（校園網路 / SSL VPN + Unpaywall / Europe PMC）**：自動下載 Open Access PDF 並接續官方 **Unpaywall API** 與 **Europe PMC（PubMed Central）** 補查合法 Green/Gold OA 與 `%PDF-` 驗證；內建 `litagent campus` 自動偵測校園網路／SSL VPN 狀態、安全喚起學校 VPN 或官方入口、產出 `PAYWALLED.md`（含學校 EZproxy、ResearchGate、**NDDS 館際合作申請欄位**與**通訊作者英文索取全文信草稿**），並支援從本機資料夾（`litagent ingest`）或 Zotero 桌面版附件（`litagent campus ingest-zotero`）一鍵匯入你合法下載的訂閱 PDF。
- **防幻覺頁碼錨點解析**：使用 `PyMuPDF` 轉出帶 `## [Page N]` 錨點的乾淨 Markdown、自動抽取圖表標題、分離參考文獻區，並可選輸出圖表頁面 PNG 供多模態模型檢視。
- **雙模式閱讀**：
  1. **Coding Agent / Subagent 模式（免額外 LLM API Key）**：產出精簡 Reading Packet，讓 Antigravity / Claude Code / Codex / Cursor 直接讀或派並行 Subagent 精讀，再寫回結構化知識庫。
  2. **LLM API 全自動模式（無人值守）**：內建零依賴 REST 客戶端，支援 OpenAI-compatible（OpenAI / OpenRouter / DeepSeek / Ollama）、Gemini、Anthropic，一條指令完成搜尋 → 篩選 → 下載 → 解析 → 精讀 → 綜述。
- **本地 Markdown / Obsidian 知識庫**：自動維護 `library.db`（SQLite）、單篇筆記 `notes/<id>.md`（含 YAML frontmatter）、總覽對比表 `INDEX.md`、綜述報告 `SYNTHESIS.md` 與 `papers.bib`。
- **零依賴模組化 HTTP API 後端（`litagent serve`）**：內建 **24 個 REST 端點**（含文獻工作流、Zotero 四維同步／查詢、Word `.docx` 引文引擎與校園網路／付費清單端點）、跨程序寫入鎖與原子檔案發布（防符號連結／Windows reparse point TOCTOU）、Host/Origin 驗證、非本機 Bearer Token 授權、SSRF 防線與 PyMuPDF 單執行緒隔離，並直接提供免建置內建 Web 工作台。
- **Zotero 6 / 7 / 10 四維分類整合**：自動將論文依「**領域 (`domain`) → 問題 (`problem`)**」建成兩層資料夾樹，搭配 `domain:`、`problem:`、`tech:`、`method:` 標籤與結構化 HTML 子筆記；支援本機 Zotero 桌面版（自動協商 Connector API v2/v3 與分頁 Local API）、Zotero RDF 匯出及雲端 Web API v3（`Zotero-Write-Token` 冪等寫入與跨程序同步鎖）。
- **Word (`.docx`) 次方上標參考文獻引擎**：在正文精準插入真正 Word 上標 `[1]`、`[1,2]`、`[1-3]`（OOXML `w:vertAlign="superscript"` + Times New Roman）並於文末自動產生 **GB/T 7714** 或 **IEEE** 參考文獻；完整保留段落粗體／斜體／超連結／表格順序／作者原附錄與既有引文，反覆插入自動依全文出現順序重排編號。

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
| Zotero 整合 | `GET /api/zotero/status` | 查詢本機 Zotero 桌面版（Connector / Local API）與雲端 Web API 連線狀態 |
| | `POST /api/zotero/sync` | 依模式（`auto`/`local`/`web`/`rdf`）與狀態同步，原子發布 `zotero_export.rdf` |
| | `GET /api/zotero/query` | 依四維分類（`domain`/`problem`/`tech`/`method`）、`collection`、`q` 與 `limit` 查詢 |
| | `GET /api/zotero/rdf` | 安全讀取資料庫內固定目標 `zotero_export.rdf`（不存在時自動產生） |
| Word 引文引擎 | `POST /api/citations/format` | 預覽並格式化 GB/T 7714 或 IEEE 行內上標與文末書目（回報 `missing_keys`） |
| | `POST /api/citations/render` | 編譯 `.docx` 內 `[[cite:...]]` 為真正上標與文末參考文獻（64 MiB 解壓保護） |
| | `POST /api/citations/insert` | 於指定錨點文字後插入引文並依全文實際順序自動重排所有編號 |
| 校園網路與付費清單 | `GET /api/campus/status` | 偵測所屬大學、目前是否為校內 IP 與已安裝 SSL VPN 用戶端（支援 `?offline=true`） |
| | `POST /api/campus/paywalled` | 原子產出 `PAYWALLED.md`（含 DOI、EZproxy、ResearchGate、NDDS 欄位與作者索取信草稿） |

### 部署適用邊界

- 本後端基於 Python 標準庫 `ThreadingHTTPServer` 與 SQLite，定位為**本機個人研究工具或受信任內網單機服務**；若需對公網提供服務，請前置 Nginx / Caddy 等反向代理提供 HTTPS/TLS 與流量治理。
- 執行期寫入失敗時會自動回滾資料庫並還原檔案；若還原本身失敗，系統會保留 `.litagent_bak_*` 備份檔並將紀錄寫入 `.litagent_recovery.json`。

---

## Zotero 四維分類整合與 Word (`.docx`) 參考文獻插入

每篇精讀筆記皆包含四維分類欄位：**領域 (`domain`)、解決問題 (`problem`)、關鍵技術 (`technology`)、具體方法 (`method`)**，自動對應 Zotero 的兩層資料夾樹（`Domain → Problem`）、統一前綴標籤（`domain:`、`problem:`、`tech:`、`method:`）與結構化 HTML 子筆記。相容 **Zotero 6 / 7 / 10**（自動偵測 Connector API 版本與原生 `citationKey` 欄位）。

```powershell
# 1. 檢查本機 Zotero 桌面版（Local API / Connector）與雲端 Web API 連線狀態
litagent zotero status

# 2. 將四維分類後的論文同步到 Zotero（自動推送執行中的 Zotero 桌面版並匯出含兩層資料夾＋PDF 的 zotero_export.rdf）
litagent zotero sync --lib ./research/demo --mode auto

# 3. 讓 AI Agent 依四維條件從 Zotero 查詢真實文獻（優先讀取本機 Zotero Local API，離線自動回退本地庫）
litagent zotero query --domain "AI for Science" --tech "LLM Agents" --lib ./research/demo --json

# 4. 在 Word (.docx) 論文中自動插入正文上標 [1] 並於文末自動編號產生參考文獻（支援 gbt7714 / ieee，重複插入自動重排）
#    完整保留既有粗體／斜體／超連結／表格順序／作者附錄與原有 EndNote 參考文獻
litagent cite insert thesis.docx --after "大幅降低實驗成本" --keys schmidgall2025_29ee65 --lib ./research/demo --style gbt7714

# 或在 Word 草稿中寫 [[cite:key1,key2]] 後一鍵編譯成正式上標與文末參考文獻
litagent cite render draft.docx --out final.docx --lib ./research/demo --style gbt7714
```

> **大型碩博士論文提醒**：若 `.docx` 含大量高解析度圖檔（例如 15 MB 以上），建議直接使用本機 CLI（`litagent cite insert` / `render`）無請求體積限制、秒級完成；若透過 HTTP API 上傳，可在啟動 `litagent serve` 時調高 `max_body_bytes` 上限。

---

## 校園網路／SSL VPN 偵測與合法訂閱論文接軌（`litagent campus`）

`fetch` 會先嘗試合法 OA PDF 與 arXiv，若未命中會自動透過官方 **Unpaywall API** 與 **Europe PMC / PubMed Central** 補查全球大學機構典藏庫與生醫公開全文（Green/Gold OA）。遇到僅限校園訂閱或學校未訂的付費論文時，使用 `litagent campus` 安全銜接合法管道（絕不繞過付費牆、絕不儲存明文密碼）：

```powershell
# 1. 偵測你所屬的大學、目前是否位於校內 IP，以及本機已安裝的 SSL VPN 用戶端
litagent campus status

# 2. 安全啟動已安裝的學校 VPN 用戶端（若尚未安裝，自動在瀏覽器開啟學校官方 SSL VPN 下載／登入頁）
litagent campus connect

# 3. 匯出所有尚未取得全文的付費論文清單 PAYWALLED.md（附 DOI、ResearchGate、可選 EZproxy、NDDS 申請欄位與英文索取信草稿）
litagent campus paywalled --lib ./research/demo

# 4. 連上校園 VPN 並透過瀏覽器存進 Zotero 桌面版後，直接將 Zotero 內合法下載的 PDF 接回 litagent 解析
litagent campus ingest-zotero --lib ./research/demo --parse
```

---

## 測試

```powershell
python -m unittest discover -s tests -v
```

---

## 安裝為全局 Agent Skill

本專案附帶完整的 [`skills/lit-research/SKILL.md`](./skills/lit-research/SKILL.md)。若希望 Antigravity、Claude Code、Codex 或其他 Agent 在任何對話中自動呼叫本工作流，複製到對應技能目錄即可：

```powershell
# Antigravity / 通用 ~/.agents/skills
Copy-Item -Recurse -Force .\skills\lit-research "$env:USERPROFILE\.agents\skills\lit-research"
# Claude Code（選用）
Copy-Item -Recurse -Force .\skills\lit-research "$env:USERPROFILE\.claude\skills\lit-research"
# Codex（選用）
Copy-Item -Recurse -Force .\skills\lit-research "$env:USERPROFILE\.codex\skills\lit-research"
```
