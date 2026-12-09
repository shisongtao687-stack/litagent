from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .models import Paper, ReadingNote
from .parser import fetch_paper_pdf, ingest_local_pdf, parse_pdf_to_markdown
from .reader import (
    LLMClient,
    export_library,
    extract_body_for_reading,
    save_note_and_markdown,
    write_reading_packet,
)
from .reader.llm_client import has_llm_credentials, resolve_llm_config
from .reader.prompts import (
    build_deep_read_prompt,
    build_screening_prompt,
    build_synthesis_prompt,
)
from .sources import search_all, snowball_paper
from .storage import LibraryStore


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _resolve_store(lib: str) -> LibraryStore:
    return LibraryStore(Path(lib))


def _format_paper_line(p: Paper) -> str:
    oa = "PDF" if (p.pdf_url or p.local_pdf_path) else "NO-PDF"
    year = p.year or "n.d."
    srcs = ",".join(p.sources)
    return (
        f"[{p.paper_id}] ({year} | cites:{p.citation_count} | {oa} | {p.status} | score:{p.relevance_score:.2f} | {srcs})\n"
        f"  {p.title}"
    )


def cmd_init(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    if args.topic:
        store.set_meta("topic", args.topic)
    index_path, bib_path = export_library(store, topic=args.topic or "")
    if args.json:
        _print_json({"library": str(store.root), "topic": store.get_meta("topic"), "index": str(index_path), "bib": str(bib_path)})
    else:
        print(f"Initialized literature library at: {store.root}")
        if args.topic:
            print(f"Topic: {args.topic}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    if args.topic:
        store.set_meta("topic", args.topic)
    elif not store.get_meta("topic"):
        store.set_meta("topic", args.query)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    papers, warnings = search_all(
        args.query,
        sources=sources,
        limit_per_source=args.limit,
        year_from=args.year_from,
        year_to=args.year_to,
        oa_only=args.oa_only,
    )

    new_count = 0
    saved_papers: list[Paper] = []
    for p in papers:
        saved, is_new = store.upsert_paper(p)
        if is_new:
            new_count += 1
        saved_papers.append(saved)

    export_library(store)

    if args.json:
        _print_json(
            {
                "query": args.query,
                "total_returned": len(saved_papers),
                "newly_added": new_count,
                "warnings": warnings,
                "papers": [p.to_dict() for p in saved_papers],
            }
        )
    else:
        for w in warnings:
            print(f"WARN: {w}", file=sys.stderr)
        print(f"Search '{args.query}': {len(saved_papers)} unique papers ({new_count} new) saved to {store.root}\n")
        for p in saved_papers[: args.show]:
            print(_format_paper_line(p))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    statuses = [s.strip() for s in args.status.split(",") if s.strip()] if args.status else None
    papers = store.list_papers(statuses=statuses, limit=args.limit, order_by=args.order)
    if args.json:
        _print_json([p.to_dict() for p in papers])
    else:
        print(f"Library: {store.root} ({len(papers)} papers shown)\n")
        for p in papers:
            print(_format_paper_line(p))
            if args.abstract and p.abstract:
                snippet = p.abstract[:280].replace("\n", " ")
                print(f"  Abstract: {snippet}{'...' if len(p.abstract) > 280 else ''}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    paper = store.get_paper(args.paper_id)
    if not paper:
        print(f"Paper not found: {args.paper_id}", file=sys.stderr)
        return 1
    note = store.get_note(args.paper_id)
    if args.json:
        _print_json({"paper": paper.to_dict(), "note": note.to_dict() if note else None})
    else:
        print(_format_paper_line(paper))
        print(f"  Authors : {', '.join(paper.authors)}")
        print(f"  Venue   : {paper.venue or 'N/A'}")
        print(f"  DOI     : {paper.doi or 'N/A'}")
        print(f"  arXiv   : {paper.arxiv_id or 'N/A'}")
        print(f"  URL     : {paper.url or 'N/A'}")
        print(f"  PDF URL : {paper.pdf_url or 'N/A'}")
        print(f"  Local   : {paper.local_pdf_path or 'N/A'}")
        print(f"  Parsed  : {paper.parsed_md_path or 'N/A'}")
        print(f"  Note    : {paper.note_md_path or 'N/A'}")
        if paper.abstract:
            print(f"\nAbstract:\n{paper.abstract}")
    return 0


def cmd_set_status(args: argparse.Namespace, target_status: str) -> int:
    store = _resolve_store(args.lib)
    updated = store.update_status(args.ids, target_status, reason=args.reason, score=args.score)
    export_library(store)
    if args.json:
        _print_json({"status": target_status, "updated": updated, "ids": args.ids})
    else:
        print(f"Marked {updated} paper(s) as `{target_status}`.")
    return 0


def cmd_snowball(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    seed = store.get_paper(args.paper_id)
    if not seed:
        print(f"Seed paper not found: {args.paper_id}", file=sys.stderr)
        return 1
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    found, warnings = snowball_paper(seed, direction=args.direction, limit=args.limit, sources=sources)
    new_count = 0
    saved: list[Paper] = []
    for p in found:
        sp, is_new = store.upsert_paper(p)
        if is_new:
            new_count += 1
        saved.append(sp)
    export_library(store)
    if args.json:
        _print_json({"seed": seed.paper_id, "returned": len(saved), "new": new_count, "warnings": warnings, "papers": [p.to_dict() for p in saved]})
    else:
        for w in warnings:
            print(f"WARN: {w}", file=sys.stderr)
        print(f"Snowball ({args.direction}) from `{seed.paper_id}`: {len(saved)} papers ({new_count} new)\n")
        for p in saved[:15]:
            print(_format_paper_line(p))
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    target = Path(args.path)
    pdf_files = sorted(target.glob("*.pdf")) if target.is_dir() else [target]
    if not pdf_files:
        print(f"No PDF files found at: {target}", file=sys.stderr)
        return 1

    ingested: list[Paper] = []
    for pdf in pdf_files:
        paper = ingest_local_pdf(
            pdf,
            store,
            paper_id=args.paper_id if len(pdf_files) == 1 else None,
            title=args.title if len(pdf_files) == 1 else None,
            enrich=not args.no_enrich,
        )
        ingested.append(paper)
        if args.parse:
            res = parse_pdf_to_markdown(
                paper,
                paper.local_pdf_path,
                store.parsed_dir,
                store.figures_dir,
                render_figures=args.render_figures,
            )
            paper.parsed_md_path = res.md_path
            paper.page_count = res.page_count
            paper.status = "parsed"
            store.upsert_paper(paper)

    export_library(store)
    if args.json:
        _print_json([p.to_dict() for p in ingested])
    else:
        for p in ingested:
            print(f"Ingested `{p.paper_id}` ({p.page_count} pages, status={p.status}): {p.title}")
    return 0


def _select_papers(store: LibraryStore, ids: list[str] | None, status_csv: str | None) -> list[Paper]:
    if ids:
        out: list[Paper] = []
        for pid in ids:
            p = store.get_paper(pid)
            if p:
                out.append(p)
        return out
    statuses = [s.strip() for s in (status_csv or "").split(",") if s.strip()]
    return store.list_papers(statuses=statuses or None)


def cmd_fetch(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    targets = _select_papers(store, args.ids, args.status)
    results = []
    for paper in targets:
        res = fetch_paper_pdf(paper, store.raw_dir, force=args.force)
        if res.ok:
            paper.local_pdf_path = res.pdf_path
            if paper.status in ("candidate", "shortlisted"):
                paper.status = "fetched"
            store.upsert_paper(paper)
        results.append(res.__dict__)
    export_library(store)

    if args.json:
        _print_json(results)
    else:
        ok_n = sum(1 for r in results if r["ok"])
        print(f"Fetched {ok_n}/{len(results)} PDF(s).")
        for r in results:
            tag = "OK" if r["ok"] else "MISS"
            print(f"  [{tag}] {r['paper_id']}: {r['reason']}")
    return 0


def cmd_parse(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    targets = _select_papers(store, args.ids, args.status)
    results = []
    topic = store.get_meta("topic", "")
    for paper in targets:
        if not paper.local_pdf_path or not Path(paper.local_pdf_path).exists():
            results.append({"paper_id": paper.paper_id, "ok": False, "reason": "local PDF missing; run fetch or ingest"})
            continue
        parsed = parse_pdf_to_markdown(
            paper,
            paper.local_pdf_path,
            store.parsed_dir,
            store.figures_dir,
            render_figures=args.render_figures,
        )
        paper.parsed_md_path = parsed.md_path
        paper.page_count = parsed.page_count
        if paper.status in ("candidate", "shortlisted", "fetched"):
            paper.status = "parsed"
        store.upsert_paper(paper)
        packet_path = ""
        if args.packet:
            packet_path = str(write_reading_packet(paper, store, topic=topic))
        results.append(
            {
                "paper_id": paper.paper_id,
                "ok": True,
                "md_path": parsed.md_path,
                "packet_path": packet_path,
                "pages": parsed.page_count,
                "body_chars": parsed.body_char_count,
                "captions": len(parsed.captions),
                "rendered_pages": len(parsed.rendered_pages),
            }
        )
    export_library(store)

    if args.json:
        _print_json(results)
    else:
        ok_n = sum(1 for r in results if r["ok"])
        print(f"Parsed {ok_n}/{len(results)} PDF(s) to Markdown.")
        for r in results:
            if r["ok"]:
                print(
                    f"  [OK] {r['paper_id']}: {r['pages']}p, {r['body_chars']} chars, "
                    f"{r['captions']} captions -> {r['md_path']}"
                )
            else:
                print(f"  [SKIP] {r['paper_id']}: {r['reason']}")
    return 0


def cmd_packet(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    paper = store.get_paper(args.paper_id)
    if not paper:
        print(f"Paper not found: {args.paper_id}", file=sys.stderr)
        return 1
    packet_path = write_reading_packet(
        paper,
        store,
        topic=args.topic or store.get_meta("topic", ""),
        max_chars=args.max_chars,
    )
    if args.stdout:
        print(packet_path.read_text(encoding="utf-8"))
    elif args.json:
        _print_json({"paper_id": paper.paper_id, "packet_path": str(packet_path)})
    else:
        print(f"Reading packet written to: {packet_path}")
    return 0


def cmd_save_note(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    paper = store.get_paper(args.paper_id)
    if not paper:
        print(f"Paper not found: {args.paper_id}", file=sys.stderr)
        return 1

    if args.from_json == "-":
        raw_text = sys.stdin.read()
    else:
        raw_text = Path(args.from_json).read_text(encoding="utf-8")

    data = json.loads(raw_text)
    data["paper_id"] = paper.paper_id
    if args.reader_model:
        data["reader_model"] = args.reader_model
    note = ReadingNote.from_dict(data)
    note_path = save_note_and_markdown(paper, note, store)
    index_path, bib_path = export_library(store)

    if args.json:
        _print_json({"paper_id": paper.paper_id, "note_path": str(note_path), "index": str(index_path), "bib": str(bib_path)})
    else:
        print(f"Saved reading note for `{paper.paper_id}` -> {note_path}")
    return 0


def cmd_screen(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    topic = args.topic or store.get_meta("topic", "")
    if not topic:
        print("Topic is required (--topic or set via init/search).", file=sys.stderr)
        return 1
    candidates = store.list_papers(statuses=["candidate"], limit=args.max_candidates, order_by="score")
    if not candidates:
        print("No candidate papers to screen.")
        return 0

    cfg = resolve_llm_config(provider=args.provider, model=args.model, base_url=args.base_url)
    client = LLMClient(cfg)
    system, user = build_screening_prompt(topic, candidates, top_k=args.top)
    result = client.complete_json(system, user)

    shortlisted: list[str] = []
    for item in result.get("shortlist") or []:
        pid = item.get("paper_id")
        if pid:
            store.update_status([pid], "shortlisted", reason=str(item.get("reason", "")), score=float(item.get("score", 0.0) or 0.0))
            shortlisted.append(pid)
    rejected: list[str] = []
    for item in result.get("reject") or []:
        pid = item.get("paper_id")
        if pid:
            store.update_status([pid], "rejected", reason=str(item.get("reason", "")))
            rejected.append(pid)

    export_library(store, topic=topic)
    if args.json:
        _print_json({"model": cfg.model, "shortlisted": shortlisted, "rejected": rejected})
    else:
        print(f"Screened {len(candidates)} candidates with {cfg.provider}/{cfg.model}: {len(shortlisted)} shortlisted, {len(rejected)} rejected.")
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    topic = args.topic or store.get_meta("topic", "")
    targets = _select_papers(store, args.ids, args.status)
    if not targets:
        print("No parsed papers ready to read.")
        return 0

    cfg = resolve_llm_config(provider=args.provider, model=args.model, base_url=args.base_url)
    client = LLMClient(cfg)
    completed = []
    for paper in targets:
        if not paper.parsed_md_path or not Path(paper.parsed_md_path).exists():
            print(f"SKIP `{paper.paper_id}`: not parsed yet.", file=sys.stderr)
            continue
        body = extract_body_for_reading(paper.parsed_md_path, max_chars=args.max_chars)
        system, user = build_deep_read_prompt(paper, body, topic=topic)
        data = client.complete_json(system, user)
        data["paper_id"] = paper.paper_id
        data["reader_model"] = f"{cfg.provider}/{cfg.model}"
        note = ReadingNote.from_dict(data)
        note_path = save_note_and_markdown(paper, note, store)
        completed.append({"paper_id": paper.paper_id, "note_path": str(note_path), "rating": note.rating})
        if not args.json:
            print(f"[READ] `{paper.paper_id}` (rating={note.rating}) -> {note_path}")

    export_library(store, topic=topic)
    if args.json:
        _print_json({"model": f"{cfg.provider}/{cfg.model}", "completed": completed})
    return 0


def cmd_synthesize(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    topic = args.topic or store.get_meta("topic", "Literature Review")
    notes = store.list_notes()
    pairs: list[tuple[Paper, ReadingNote]] = []
    for pid, note in notes.items():
        paper = store.get_paper(pid)
        if paper:
            pairs.append((paper, note))
    if not pairs:
        print("No reading notes available to synthesize.", file=sys.stderr)
        return 1

    cfg = resolve_llm_config(provider=args.provider, model=args.model, base_url=args.base_url)
    client = LLMClient(cfg)
    system, user = build_synthesis_prompt(topic, pairs)
    md = client.complete(system, user, json_mode=False)

    out_path = store.root / "SYNTHESIS.md"
    out_path.write_text(md.strip() + "\n", encoding="utf-8")
    export_library(store, topic=topic)
    if args.json:
        _print_json({"synthesis_path": str(out_path), "papers_count": len(pairs), "model": f"{cfg.provider}/{cfg.model}"})
    else:
        print(f"Synthesized {len(pairs)} papers -> {out_path}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    index_path, bib_path = export_library(store)
    if args.json:
        _print_json({"index": str(index_path), "bib": str(bib_path), "counts": store.status_counts()})
    else:
        print(f"Exported:\n  INDEX : {index_path}\n  BibTeX: {bib_path}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    store = _resolve_store(args.lib)
    counts = store.status_counts()
    total = sum(counts.values())
    payload = {
        "library": str(store.root),
        "topic": store.get_meta("topic", ""),
        "total": total,
        "counts": counts,
        "llm_api_configured": has_llm_credentials(),
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"Library : {store.root}")
        print(f"Topic   : {payload['topic'] or '(not set)'}")
        print(f"Total   : {total} papers | {counts}")
        print(f"LLM API : {'configured' if payload['llm_api_configured'] else 'not configured (use Agent mode)'}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """One-command end-to-end pipeline supporting both `agent` (no API key) and `api` modes."""
    store = _resolve_store(args.lib)
    topic = args.topic or args.query
    store.set_meta("topic", topic)

    mode = args.mode
    if mode == "auto":
        mode = "api" if has_llm_credentials() else "agent"

    print(f"=== litagent run ({mode} mode) | query: {args.query} ===")
    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    papers, warnings = search_all(
        args.query,
        sources=sources,
        limit_per_source=args.limit,
        year_from=args.year_from,
        year_to=args.year_to,
        oa_only=args.oa_only,
    )
    for w in warnings:
        print(f"WARN: {w}", file=sys.stderr)
    saved = [store.upsert_paper(p)[0] for p in papers]
    print(f"[1/4] Discovered {len(saved)} unique papers.")

    if mode == "api":
        cfg = resolve_llm_config(provider=args.provider, model=args.model, base_url=args.base_url)
        client = LLMClient(cfg)
        candidates = store.list_papers(statuses=["candidate"], limit=30, order_by="score")
        if candidates:
            system, user = build_screening_prompt(topic, candidates, top_k=args.top)
            res = client.complete_json(system, user)
            for item in res.get("shortlist") or []:
                if item.get("paper_id"):
                    store.update_status([item["paper_id"]], "shortlisted", reason=str(item.get("reason", "")))
        shortlisted = store.list_papers(statuses=["shortlisted"], limit=args.top, order_by="score")
    else:
        # Heuristic auto-shortlist top OA papers so reading packets are immediately prepared
        oa_candidates = [p for p in store.list_papers(statuses=["candidate"], order_by="score") if p.pdf_url]
        picked = oa_candidates[: args.top]
        store.update_status([p.paper_id for p in picked], "shortlisted", reason="auto-shortlisted top OA by heuristic score")
        shortlisted = store.list_papers(statuses=["shortlisted"], limit=args.top, order_by="score")

    print(f"[2/4] Shortlisted {len(shortlisted)} papers for full-text fetch.")

    parsed_packets: list[str] = []
    for p in shortlisted:
        fres = fetch_paper_pdf(p, store.raw_dir)
        if not fres.ok:
            print(f"  [MISS] {p.paper_id}: {fres.reason}")
            continue
        p.local_pdf_path = fres.pdf_path
        p.status = "fetched"
        store.upsert_paper(p)

        pres = parse_pdf_to_markdown(p, p.local_pdf_path, store.parsed_dir, store.figures_dir, render_figures=args.render_figures)
        p.parsed_md_path = pres.md_path
        p.page_count = pres.page_count
        p.status = "parsed"
        store.upsert_paper(p)
        pkt = write_reading_packet(p, store, topic=topic)
        parsed_packets.append(str(pkt))
        print(f"  [PARSED] {p.paper_id} ({pres.page_count}p) -> {pkt}")

    print(f"[3/4] Fetched & parsed {len(parsed_packets)} papers.")

    if mode == "api":
        cfg = resolve_llm_config(provider=args.provider, model=args.model, base_url=args.base_url)
        client = LLMClient(cfg)
        for p in store.list_papers(statuses=["parsed"]):
            body = extract_body_for_reading(p.parsed_md_path)
            sys_p, usr_p = build_deep_read_prompt(p, body, topic=topic)
            data = client.complete_json(sys_p, usr_p)
            data["paper_id"] = p.paper_id
            data["reader_model"] = f"{cfg.provider}/{cfg.model}"
            save_note_and_markdown(p, ReadingNote.from_dict(data), store)
            print(f"  [READ] {p.paper_id}")

        notes = store.list_notes()
        pairs = [(store.get_paper(pid), n) for pid, n in notes.items() if store.get_paper(pid)]
        if pairs:
            sys_s, usr_s = build_synthesis_prompt(topic, pairs)  # type: ignore[arg-type]
            md = client.complete(sys_s, usr_s, json_mode=False)
            (store.root / "SYNTHESIS.md").write_text(md.strip() + "\n", encoding="utf-8")
            print(f"[4/4] Literature review written to {store.root / 'SYNTHESIS.md'}")
    else:
        print("[4/4] Agent Mode ready! Read each packet above and save notes with:")
        print(f'      litagent save-note <paper_id> --lib "{store.root}" --from-json <note.json>')

    index_path, bib_path = export_library(store, topic=topic)
    print(f"\nOutputs updated:\n  INDEX : {index_path}\n  BibTeX: {bib_path}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .backend import BackendConfig, create_server

    try:
        allowed_hosts = tuple(h.strip() for h in (args.allowed_hosts or "").split(",") if h.strip())
        config = BackendConfig(
            lib_dir=args.lib,
            host=args.host,
            port=args.port,
            cors_origin=args.cors_origin,
            auth_token=args.auth_token,
            allowed_hosts=allowed_hosts,
        )
        with create_server(config) as server:
            print(f"Serving litagent on http://{args.host}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except (ValueError, OSError) as exc:
        print(f"litagent serve: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_zotero_status(args: argparse.Namespace) -> int:
    from .zotero import ZoteroClient

    info = ZoteroClient().status()
    if args.json:
        _print_json(info)
    else:
        print(f"Zotero Desktop Connector ({info['local_url']}): {'ONLINE' if info['local_connector_reachable'] else 'OFFLINE'}")
        print(f"Zotero Desktop Local API Read : {'ENABLED' if info['local_api_readable'] else 'DISABLED'}")
        if info["local_api_hint"]:
            print(f"  Hint: {info['local_api_hint']}")
        print(f"Zotero Web API (Cloud)        : {'CONNECTED' if info['web_api_reachable'] else ('CONFIGURED (unreachable)' if info['web_api_configured'] else 'not configured')}")
    return 0


def cmd_zotero_sync(args: argparse.Namespace) -> int:
    from .zotero import ZoteroClient

    store = _resolve_store(args.lib)
    statuses = [s.strip() for s in args.status.split(",") if s.strip()] if args.status else None
    res = ZoteroClient().sync_library(store, statuses=statuses, mode=args.mode, rdf_out=args.rdf_out)
    if args.json:
        _print_json(res)
    else:
        print(f"Zotero sync ({res.get('channel')}): {res.get('total_selected', 0)} paper(s) processed.")
        print(f"  RDF Export: {res.get('rdf_path')}")
        if res.get("created") is not None:
            print(f"  Created: {res['created']} | Skipped existing: {res.get('skipped_existing', 0)}")
        if res.get("pushed") is not None:
            print(f"  Pushed to Zotero Desktop: {res['pushed']}")
        if res.get("hint"):
            print(f"  Note: {res['hint']}")
    return 0


def cmd_zotero_query(args: argparse.Namespace) -> int:
    from .zotero import ZoteroClient

    fallback = _resolve_store(args.lib) if args.lib and Path(args.lib).exists() else None
    res = ZoteroClient().query(
        domain=args.domain or "",
        problem=args.problem or "",
        technology=args.tech or "",
        method=args.method or "",
        q=args.q or "",
        collection=args.collection or "",
        limit=args.limit,
        fallback_store=fallback,
    )
    if args.json:
        _print_json(res)
    else:
        print(f"Source: {res['source']} ({res['matched']}/{res['total_in_source']} matched)\n")
        for item in res["items"]:
            print(f"[{item['citation_key']}] ({item['year'] or 'n.d.'} | {item['venue'] or 'N/A'}) {item['title']}")
            dims = [
                f"Domain: {item['domain']}" if item["domain"] else "",
                f"Problem: {item['problem']}" if item["problem"] else "",
                f"Tech: {', '.join(item['technology'])}" if item["technology"] else "",
                f"Method: {', '.join(item['method'])}" if item["method"] else "",
            ]
            dim_line = " | ".join(d for d in dims if d)
            if dim_line:
                print(f"  {dim_line}")
    return 0


def cmd_cite_insert(args: argparse.Namespace) -> int:
    from .docx_cite import insert_citation_after
    from .zotero import ZoteroClient

    fallback = _resolve_store(args.lib) if args.lib and Path(args.lib).exists() else None
    client = ZoteroClient()
    resolver = client.resolution_snapshot(fallback)
    keys = [k.strip() for k in args.keys.split(",") if k.strip()]
    try:
        res = insert_citation_after(
            args.docx,
            args.after,
            keys,
            resolver,
            output_docx=args.out,
            style=args.style,
            heading=args.heading,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"litagent cite insert: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _print_json(res.__dict__)
    else:
        print(f"Updated Word document: {res.output_path} ({res.citation_count} references, style={res.style})")
        if res.missing_keys:
            print(f"WARN: Unresolved citation keys: {', '.join(res.missing_keys)}", file=sys.stderr)
        for ref in res.references:
            print(f"  {ref['formatted']}")
    return 0


def cmd_cite_render(args: argparse.Namespace) -> int:
    from .docx_cite import render_citations_docx
    from .zotero import ZoteroClient

    fallback = _resolve_store(args.lib) if args.lib and Path(args.lib).exists() else None
    client = ZoteroClient()
    resolver = client.resolution_snapshot(fallback)
    out = args.out or args.docx
    try:
        res = render_citations_docx(
            args.docx,
            out,
            resolver,
            style=args.style,
            heading=args.heading,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"litagent cite render: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _print_json(res.__dict__)
    else:
        print(f"Rendered Word document: {res.output_path} ({res.citation_count} references, style={res.style})")
        if res.missing_keys:
            print(f"WARN: Unresolved citation keys: {', '.join(res.missing_keys)}", file=sys.stderr)
        for ref in res.references:
            print(f"  {ref['formatted']}")
    return 0


def cmd_campus_status(args: argparse.Namespace) -> int:
    from .access import detect_campus_network

    info = detect_campus_network(
        campus_domain=args.domain,
        vpn_server=args.vpn_server,
        probe_public_ip=not args.offline,
    )
    if args.json:
        _print_json(info)
    else:
        print(f"Detected Campus   : {info['detected_campus']}")
        print(f"Active Wi-Fi SSID : {info['active_ssid'] or 'N/A'}")
        print(f"On Campus IP      : {'YES' if info['on_campus_ip'] else 'NO'}")
        if info["public_ip_org"]:
            print(f"Network Org       : {info['public_ip_org']} ({info['public_ip_hostname'] or 'no rDNS'})")
        print(f"Installed VPNs    : {', '.join(info['installed_vpn_clients']) or 'None detected'}")
        print(f"Campus VPN Server : {info['recommended_vpn_server'] or 'N/A'}")
        print(f"Campus VPN Portal : {info['recommended_vpn_portal'] or 'N/A'}")
        print(f"Next Step         : {info['next_step']}")
    return 0


def cmd_campus_connect(args: argparse.Namespace) -> int:
    from .access import launch_vpn

    try:
        res = launch_vpn(
            vpn_server=args.vpn_server,
            portal_url=args.portal_url,
            campus_domain=args.domain,
            probe_public_ip=False,
        )
    except ValueError as exc:
        print(f"litagent campus connect: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(res)
    else:
        print(res["message"])
    return 0


def cmd_campus_paywalled(args: argparse.Namespace) -> int:
    from .access import detect_campus_network, export_paywalled_report

    store = _resolve_store(args.lib)
    portal = args.vpn_portal
    if not portal:
        detected = detect_campus_network(probe_public_ip=False)
        portal = detected.get("recommended_vpn_portal", "")
    statuses = [s.strip() for s in args.status.split(",") if s.strip()] if args.status else None
    res = export_paywalled_report(
        store,
        ezproxy_prefix=args.ezproxy_prefix,
        vpn_portal=portal,
        statuses=statuses,
    )
    if args.json:
        _print_json({k: v for k, v in res.items() if k != "markdown"})
    else:
        print(f"Exported {res['path']} ({res['count']} paper(s) needing institutional/manual PDF download)")
    return 0


def cmd_campus_ingest_zotero(args: argparse.Namespace) -> int:
    from .access import ingest_zotero_storage_pdfs

    store = _resolve_store(args.lib)
    try:
        res = ingest_zotero_storage_pdfs(
            store,
            zotero_dir=args.zotero_dir,
            match_only=not args.all,
            parse=args.parse,
        )
    except FileNotFoundError as exc:
        print(f"litagent campus ingest-zotero: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(res)
    else:
        print(
            f"Scanned {res['scanned_pdfs']} Zotero PDF(s) in {res['zotero_storage']}: "
            f"ingested {res['ingested_count']}, skipped_existing {res['skipped_already_have_pdf']}, "
            f"unmatched {res['skipped_unmatched']}"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="litagent",
        description="Autonomous literature search, PDF parsing, and dual-mode (Agent + LLM API) reading toolkit.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Serve the library HTTP API")
    serve.add_argument("--lib", default="./lit_library")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--cors-origin", default="")
    serve.add_argument("--auth-token", default=os.getenv("LITAGENT_API_TOKEN", ""))
    serve.add_argument("--allowed-hosts", default="", help="Comma-separated allowed Host headers (useful with 0.0.0.0 or ::)")
    serve.set_defaults(func=cmd_serve)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--lib", default="./lit_library", help="Path to the literature library folder (default: ./lit_library)")
        p.add_argument("--json", action="store_true", help="Output machine-readable JSON")

    def add_llm_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--provider", default=None, help="LLM provider: openai | gemini | anthropic")
        p.add_argument("--model", default=None, help="Model override (or set LITAGENT_MODEL)")
        p.add_argument("--base-url", default=None, help="Custom OpenAI-compatible base URL")

    p_init = sub.add_parser("init", help="Initialize a literature library folder")
    add_common(p_init)
    p_init.add_argument("--topic", default="", help="Research topic description")
    p_init.set_defaults(func=cmd_init)

    p_search = sub.add_parser("search", help="Search OpenAlex, Semantic Scholar, and arXiv")
    add_common(p_search)
    p_search.add_argument("query", help="Search query string")
    p_search.add_argument("--sources", default="openalex,semantic_scholar,arxiv", help="Comma-separated sources")
    p_search.add_argument("--limit", type=int, default=15, help="Results per source (default: 15)")
    p_search.add_argument("--year-from", type=int, default=None)
    p_search.add_argument("--year-to", type=int, default=None)
    p_search.add_argument("--oa-only", action="store_true", help="Only Open Access papers")
    p_search.add_argument("--topic", default="", help="Optional topic label to store")
    p_search.add_argument("--show", type=int, default=15, help="Max results printed to terminal")
    p_search.set_defaults(func=cmd_search)

    p_list = sub.add_parser("list", help="List papers in the library")
    add_common(p_list)
    p_list.add_argument("--status", default="", help="Filter statuses (comma-separated)")
    p_list.add_argument("--order", choices=["score", "citations", "year", "updated"], default="score")
    p_list.add_argument("--limit", type=int, default=30)
    p_list.add_argument("--abstract", action="store_true", help="Show abstract snippets")
    p_list.set_defaults(func=cmd_list)

    p_show = sub.add_parser("show", help="Show full metadata for one paper")
    add_common(p_show)
    p_show.add_argument("paper_id")
    p_show.set_defaults(func=cmd_show)

    for cmd_name, target_st in (("shortlist", "shortlisted"), ("reject", "rejected")):
        p_st = sub.add_parser(cmd_name, help=f"Mark papers as {target_st}")
        add_common(p_st)
        p_st.add_argument("ids", nargs="+", help="Paper IDs")
        p_st.add_argument("--reason", default=None)
        p_st.add_argument("--score", type=float, default=None)
        p_st.set_defaults(func=lambda a, st=target_st: cmd_set_status(a, st))

    p_snow = sub.add_parser("snowball", help="Expand references and citations from a seed paper")
    add_common(p_snow)
    p_snow.add_argument("paper_id")
    p_snow.add_argument("--direction", choices=["both", "references", "citations"], default="both")
    p_snow.add_argument("--limit", type=int, default=10)
    p_snow.add_argument("--sources", default="openalex,semantic_scholar")
    p_snow.set_defaults(func=cmd_snowball)

    p_ingest = sub.add_parser("ingest", help="Import local PDF file or folder (e.g. paywalled papers)")
    add_common(p_ingest)
    p_ingest.add_argument("path", help="PDF file or directory of PDFs")
    p_ingest.add_argument("--paper-id", default=None, help="Attach PDF to an existing paper_id")
    p_ingest.add_argument("--title", default=None, help="Override title")
    p_ingest.add_argument("--no-enrich", action="store_true", help="Skip OpenAlex DOI enrichment")
    p_ingest.add_argument("--parse", action="store_true", help="Also parse to Markdown immediately")
    p_ingest.add_argument("--render-figures", action="store_true", help="Render figure pages to PNG")
    p_ingest.set_defaults(func=cmd_ingest)

    p_fetch = sub.add_parser("fetch", help="Download Open Access PDFs")
    add_common(p_fetch)
    p_fetch.add_argument("--ids", nargs="*", default=None, help="Specific paper IDs")
    p_fetch.add_argument("--status", default="shortlisted", help="Status filter when --ids not given")
    p_fetch.add_argument("--force", action="store_true")
    p_fetch.set_defaults(func=cmd_fetch)

    p_parse = sub.add_parser("parse", help="Parse downloaded PDFs to page-anchored Markdown")
    add_common(p_parse)
    p_parse.add_argument("--ids", nargs="*", default=None)
    p_parse.add_argument("--status", default="fetched")
    p_parse.add_argument("--render-figures", action="store_true", help="Render pages with figures/tables as PNG")
    p_parse.add_argument("--packet", action="store_true", help="Also generate Agent reading packets")
    p_parse.set_defaults(func=cmd_parse)

    p_pkt = sub.add_parser("packet", help="Generate a reading packet for an AI Agent / Subagent")
    add_common(p_pkt)
    p_pkt.add_argument("paper_id")
    p_pkt.add_argument("--topic", default="")
    p_pkt.add_argument("--max-chars", type=int, default=48000)
    p_pkt.add_argument("--stdout", action="store_true", help="Print packet directly to stdout")
    p_pkt.set_defaults(func=cmd_packet)

    p_save = sub.add_parser("save-note", help="Save a structured JSON reading note produced by an AI Agent")
    add_common(p_save)
    p_save.add_argument("paper_id")
    p_save.add_argument("--from-json", required=True, help="Path to JSON file, or '-' to read from stdin")
    p_save.add_argument("--reader-model", default="agent")
    p_save.set_defaults(func=cmd_save_note)

    p_screen = sub.add_parser("screen", help="[LLM API mode] Auto-screen candidates")
    add_common(p_screen)
    add_llm_args(p_screen)
    p_screen.add_argument("--topic", default="")
    p_screen.add_argument("--top", type=int, default=6)
    p_screen.add_argument("--max-candidates", type=int, default=30)
    p_screen.set_defaults(func=cmd_screen)

    p_read = sub.add_parser("read", help="[LLM API mode] Deep-read parsed papers via LLM API")
    add_common(p_read)
    add_llm_args(p_read)
    p_read.add_argument("--ids", nargs="*", default=None)
    p_read.add_argument("--status", default="parsed")
    p_read.add_argument("--topic", default="")
    p_read.add_argument("--max-chars", type=int, default=48000)
    p_read.set_defaults(func=cmd_read)

    p_syn = sub.add_parser("synthesize", help="[LLM API mode] Synthesize all reading notes into SYNTHESIS.md")
    add_common(p_syn)
    add_llm_args(p_syn)
    p_syn.add_argument("--topic", default="")
    p_syn.set_defaults(func=cmd_synthesize)

    p_exp = sub.add_parser("export", help="Regenerate INDEX.md and papers.bib")
    add_common(p_exp)
    p_exp.set_defaults(func=cmd_export)

    p_stat = sub.add_parser("status", help="Show library summary and API status")
    add_common(p_stat)
    p_stat.set_defaults(func=cmd_status)

    p_run = sub.add_parser("run", help="End-to-end pipeline (supports both Agent mode and LLM API mode)")
    add_common(p_run)
    add_llm_args(p_run)
    p_run.add_argument("query", help="Search query")
    p_run.add_argument("--topic", default="", help="Research topic label")
    p_run.add_argument("--sources", default="openalex,semantic_scholar,arxiv")
    p_run.add_argument("--limit", type=int, default=15)
    p_run.add_argument("--top", type=int, default=5, help="Max papers to shortlist & parse")
    p_run.add_argument("--year-from", type=int, default=None)
    p_run.add_argument("--year-to", type=int, default=None)
    p_run.add_argument("--oa-only", action="store_true")
    p_run.add_argument("--render-figures", action="store_true")
    p_run.add_argument("--mode", choices=["auto", "agent", "api"], default="auto")
    p_run.set_defaults(func=cmd_run)

    # Zotero integration commands
    p_zot = sub.add_parser("zotero", help="Sync categorized papers to Zotero and query Zotero library")
    zsub = p_zot.add_subparsers(dest="zotero_cmd", required=True)

    p_zstat = zsub.add_parser("status", help="Check Zotero Desktop Local API / Connector and Web API status")
    p_zstat.add_argument("--json", action="store_true")
    p_zstat.set_defaults(func=cmd_zotero_status)

    p_zsync = zsub.add_parser("sync", help="Sync 4D-categorized papers (Domain/Problem/Tech/Method) to Zotero")
    add_common(p_zsync)
    p_zsync.add_argument("--mode", choices=["auto", "local", "web", "rdf"], default="auto")
    p_zsync.add_argument("--status", default="read,parsed,fetched,shortlisted", help="Comma-separated paper statuses to sync")
    p_zsync.add_argument("--rdf-out", default=None, help="Optional path for Zotero RDF export file")
    p_zsync.set_defaults(func=cmd_zotero_sync)

    p_zq = zsub.add_parser("query", help="Query Zotero library by domain, problem, tech, method, or keyword")
    add_common(p_zq)
    p_zq.add_argument("--domain", default="")
    p_zq.add_argument("--problem", default="")
    p_zq.add_argument("--tech", default="")
    p_zq.add_argument("--method", default="")
    p_zq.add_argument("--collection", default="")
    p_zq.add_argument("--q", default="")
    p_zq.add_argument("--limit", type=int, default=20)
    p_zq.set_defaults(func=cmd_zotero_query)

    # Word (.docx) citation commands
    p_cite = sub.add_parser("cite", help="Insert superscript [1] citations & end-of-document References into Word (.docx)")
    csub = p_cite.add_subparsers(dest="cite_cmd", required=True)

    p_cins = csub.add_parser("insert", help="Insert a superscript citation after anchor text and renumber References")
    add_common(p_cins)
    p_cins.add_argument("docx", help="Input Word .docx path")
    p_cins.add_argument("--after", required=True, help="Exact anchor phrase in paragraph to insert citation after")
    p_cins.add_argument("--keys", required=True, help="Comma-separated citation keys (paper_id, Zotero key, DOI, or arXiv ID)")
    p_cins.add_argument("--out", default=None, help="Output .docx path (default: update input in place)")
    p_cins.add_argument("--style", choices=["gbt7714", "ieee"], default="gbt7714")
    p_cins.add_argument("--heading", default="參考文獻")
    p_cins.set_defaults(func=cmd_cite_insert)

    p_cren = csub.add_parser("render", help="Render [[cite:key1,key2]] placeholders into superscript [1] + References")
    add_common(p_cren)
    p_cren.add_argument("docx", help="Input draft Word .docx path")
    p_cren.add_argument("--out", default=None, help="Output .docx path (default: update input in place)")
    p_cren.add_argument("--style", choices=["gbt7714", "ieee"], default="gbt7714")
    p_cren.add_argument("--heading", default="參考文獻")
    p_cren.set_defaults(func=cmd_cite_render)

    # Campus network / SSL VPN & legal institutional access helpers
    p_cam = sub.add_parser("campus", help="Detect campus network/SSL VPN, export PAYWALLED.md, and import Zotero PDFs")
    cam_sub = p_cam.add_subparsers(dest="campus_cmd", required=True)

    p_cstat = cam_sub.add_parser("status", help="Detect university network, campus IP, and installed SSL VPN clients")
    p_cstat.add_argument("--domain", default="", help="Optional campus domain hint (e.g. mcut.edu.tw)")
    p_cstat.add_argument("--vpn-server", default="", help="Optional campus SSL VPN host (e.g. vpn.mcut.edu.tw)")
    p_cstat.add_argument("--offline", action="store_true", help="Skip public IP organization probe")
    p_cstat.add_argument("--json", action="store_true")
    p_cstat.set_defaults(func=cmd_campus_status)

    p_cconn = cam_sub.add_parser("connect", help="Launch installed SSL VPN client or open official school VPN portal")
    p_cconn.add_argument("--domain", default="", help="Optional campus domain hint")
    p_cconn.add_argument("--vpn-server", default="", help="Optional campus SSL VPN host")
    p_cconn.add_argument("--portal-url", default="", help="Optional explicit https:// VPN portal URL")
    p_cconn.add_argument("--json", action="store_true")
    p_cconn.set_defaults(func=cmd_campus_connect)

    p_cpay = cam_sub.add_parser("paywalled", help="Export PAYWALLED.md checklist for papers missing local PDFs")
    add_common(p_cpay)
    p_cpay.add_argument("--ezproxy-prefix", default="", help="Optional school EZproxy prefix (https://...)")
    p_cpay.add_argument("--vpn-portal", default="", help="Optional school SSL VPN portal URL")
    p_cpay.add_argument("--status", default="shortlisted,candidate,fetched", help="Comma-separated statuses to check")
    p_cpay.set_defaults(func=cmd_campus_paywalled)

    p_czot = cam_sub.add_parser("ingest-zotero", help="Import PDFs legally saved in local Zotero storage into library")
    add_common(p_czot)
    p_czot.add_argument("--zotero-dir", default=None, help="Optional Zotero storage dir (default: ~/Zotero/storage)")
    p_czot.add_argument("--all", action="store_true", help="Also ingest Zotero PDFs not yet in library catalog")
    p_czot.add_argument("--parse", action="store_true", help="Parse imported PDFs immediately")
    p_czot.set_defaults(func=cmd_campus_ingest_zotero)

    return parser


def main(argv: list[str] | None = None) -> int:
    # Ensure UTF-8 stdout on Windows terminals
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
