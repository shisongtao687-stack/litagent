from .. import schemas_zotero_cite as schemas


def register(router, service):
    cite = service.citation_service
    router.add("POST", "/api/citations/format", lambda p, q, b: cite.format_entries(**schemas.citation_format(b)))
    router.add("POST", "/api/citations/render", lambda p, q, b: cite.render_docx(**schemas.citation_render(b)))
    router.add("POST", "/api/citations/insert", lambda p, q, b: cite.insert_docx(**schemas.citation_insert(b)))
