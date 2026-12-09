---
name: lit-research
description: Autonomous academic literature discovery, citation snowballing, PDF parsing, and grounded deep-reading workflow powered by `litagent`. Use when the user asks to search papers, track a research area, deep-read PDFs (open-access or local), build a Markdown/Obsidian literature knowledge base, compare papers, or write a grounded literature review.
---

# Autonomous Literature Research Skill (`lit-research`)

Follow this workflow to autonomously search, filter, download, parse, deep-read, and synthesize scientific literature with strict anti-hallucination grounding.

## Prerequisites

Ensure `litagent` is runnable (`litagent --help` or `python -m litagent --help`).
Choose a dedicated library directory per research topic, e.g. `./research/<topic_slug>` via `--lib <dir>`.

## Standard Operating Procedure

### 1. Initialize & Multi-Source Search
Decompose the user's research question into 1–3 concise English academic queries (even if the user asked in Chinese, academic APIs index English metadata far better).

```bash
litagent init --lib ./research/<topic> --topic "<Research Topic>"
litagent search "<query 1>" --lib ./research/<topic> --sources openalex,semantic_scholar,arxiv --year-from 2022 --limit 15 --json
```
- Run additional queries if the topic spans multiple subfields. `litagent` automatically deduplicates by DOI, arXiv ID, and normalized title.
- If a source returns a rate-limit warning (e.g., Semantic Scholar without `S2_API_KEY`), proceed with the remaining sources.

### 2. Screen Candidates (Title + Abstract Triage)
Inspect candidates before downloading full PDFs so irrelevant papers never bloat context:

```bash
litagent list --lib ./research/<topic> --status candidate --order score --limit 30 --json
```
Evaluate relevance, recency, citation impact, and diversity of methods, then mark selections:

```bash
litagent shortlist <id1> <id2> <id3> --lib ./research/<topic> --reason "<short rationale>"
litagent reject <off_topic_id> --lib ./research/<topic> --reason "Off-topic"
```

### 3. Optional Citation Snowballing
For 1–2 seminal or highly relevant papers, expand backward (references) and forward (citing papers) to avoid missing key work:

```bash
litagent snowball <seed_paper_id> --lib ./research/<topic> --direction both --limit 10
```
Screen newly discovered papers and shortlist any essential additions.

### 4. Fetch Full Text (+ Paywall Handling)
Download Open Access PDFs for shortlisted papers:

```bash
litagent fetch --lib ./research/<topic> --status shortlisted --json
```
- **Paywalled papers**: Never attempt to bypass paywalls or CAPTCHAs. Clearly list any missed papers (Title, DOI, URL) and tell the user they can drop legally obtained PDFs into a folder and run:
  ```bash
  litagent ingest <pdf_path_or_dir> --lib ./research/<topic> --parse
  ```
  (Or attach a specific PDF to an existing entry with `--paper-id <id>`.)

### 5. Parse PDFs to Page-Anchored Markdown
Convert fetched PDFs into clean `[Page N]`-anchored Markdown and Agent reading packets:

```bash
litagent parse --lib ./research/<topic> --status fetched --packet --json
```
- Add `--render-figures` if the topic relies heavily on charts, waveforms, architectures, or tables so page PNGs are saved under `parsed/figures/<paper_id>/` for multimodal inspection.

### 6. Grounded Deep Reading (Dual Mode)

#### Mode A — Coding Agent / Subagent Mode (Default, Zero API Key)
1. For each parsed paper, read `parsed/<paper_id>_packet.md` (or launch parallel subagents, one paper per subagent, when reading 3+ papers).
2. Follow the **Anti-Hallucination Rules**:
   - Use ONLY information present in the parsed text (and rendered figure PNGs if inspected).
   - Attach exact page citations `[p.N]` to every key finding, quantitative number, limitation, and quote.
   - If a detail is absent, explicitly write `"Not specified in provided text"`.
3. Save each paper's structured JSON note:
   ```bash
   litagent save-note <paper_id> --lib ./research/<topic> --from-json <note.json> --reader-model "<your_model_name>"
   ```
   This persists the note to SQLite, writes Obsidian-compatible `notes/<paper_id>.md`, and updates `INDEX.md` + `papers.bib`.

#### Mode B — Unattended LLM API Mode (When API Key is Configured)
If the user explicitly wants unattended API execution (`OPENAI_API_KEY` / `GEMINI_API_KEY` / `ANTHROPIC_API_KEY`):
```bash
litagent read --lib ./research/<topic> --status parsed
litagent synthesize --lib ./research/<topic>
```

### 7. Cross-Paper Synthesis & Verification
In Mode A, read all `notes/<paper_id>.md` files and write `<lib>/SYNTHESIS.md` containing:
1. **Executive Summary**
2. **Taxonomy & Methodological Comparison** (Markdown comparison table)
3. **Key Findings & Quantitative Trends**
4. **Contradictions, Limitations & Open Research Gaps**
5. **Recommended Reading Order**

Every factual claim in `SYNTHESIS.md` MUST cite `[paper_id, p.N]` from the verified reading notes. Never cite papers not present in the library.

Finally, refresh the index and BibTeX:
```bash
litagent export --lib ./research/<topic>
```
Present clickable links to `INDEX.md`, `SYNTHESIS.md`, `papers.bib`, and individual `notes/<paper_id>.md` files.

### 8. Four-Dimensional Classification & Zotero Sync
Always populate the 4 taxonomy fields in every `ReadingNote` JSON (`domain`, `problem`, `technology`, `method`) so papers are cleanly classified by **Domain / Problem / Technology / Method** in Zotero (`Collections: Domain -> Problem`, `Tags: domain:*, problem:*, tech:*, method:*`, plus structured HTML child notes).

Check Zotero connection and sync:
```bash
litagent zotero status
litagent zotero sync --lib ./research/<topic> --mode auto
```
- When `ZOTERO_API_KEY` + `ZOTERO_USER_ID` are set, syncs via Zotero Web API v3 (2-level collections + dedup + child notes).
- Otherwise pushes directly to running Zotero Desktop via Local Connector AND writes `<lib>/zotero_export.rdf` (preserving 2-level collections, 4D tags, HTML notes, and local PDF attachments for 1-click Zotero `File -> Import`).

### 9. Writing Word (`.docx`) Papers with Grounded Zotero Citations (`[1]` Superscript + End References)
When the user asks to cite papers from Zotero into a Word `.docx` paper:
1. **Query Zotero first** (never invent citations):
   ```bash
   litagent zotero query --domain "<domain>" --tech "<tech>" --method "<method>" --problem "<problem>" --q "<keyword>" --lib ./research/<topic> --json
   ```
2. **Insert superscript `[1]` citations and auto-number the end-of-document References** (GB/T 7714 default, or `--style ieee`):
   - **Direct insertion into an existing `.docx`** (automatically renumbers all existing & new citations in order of appearance):
     ```bash
     litagent cite insert thesis.docx --after "<exact end phrase of sentence>" --keys <key1,key2> --lib ./research/<topic> --style gbt7714
     ```
   - **Draft placeholder compilation** (write `[[cite:key1,key2]]` in draft `.docx`, then compile cleanly):
     ```bash
     litagent cite render draft.docx --out final.docx --lib ./research/<topic> --style gbt7714
     ```

### 10. Campus Network / SSL VPN & Legal Paywalled Paper Workflow
Never attempt to bypass publisher paywalls or ask the user for plaintext campus passwords in chat. Instead:
1. `litagent fetch` automatically tries direct OA URLs, arXiv PDFs, and official **Unpaywall + Europe PMC (PubMed Central)** legal OA repositories.
2. Check whether the user is on campus IP or needs to launch their university SSL VPN:
   ```bash
   litagent campus status
   litagent campus connect
   ```
3. Generate `PAYWALLED.md` for shortlisted papers still lacking a local PDF (includes DOI, ResearchGate link, optional school EZproxy prefix, **NDDS interlibrary loan fields**, and **Corresponding Author English full-text request email drafts**):
   ```bash
   litagent campus paywalled --lib ./research/<topic>
   ```
4. Once the user legally downloads PDFs via campus VPN (either into a folder or via Zotero Connector into Zotero Desktop), import & parse them seamlessly:
   ```bash
   litagent ingest ./downloaded_pdfs --lib ./research/<topic> --parse
   # or directly import PDFs saved in local Zotero storage:
   litagent campus ingest-zotero --lib ./research/<topic> --parse
   ```

