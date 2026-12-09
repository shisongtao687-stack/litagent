from .. import schemas_zotero_cite as schemas


def register(router, service):
    zotero = service.zotero_service
    router.add("GET", "/api/zotero/status", lambda p, q, b: zotero.status())
    router.add("POST", "/api/zotero/sync", lambda p, q, b: zotero.sync(**schemas.zotero_sync(b)))
    router.add("GET", "/api/zotero/query", lambda p, q, b: zotero.query(**schemas.zotero_query_params(q)))
    router.add("GET", "/api/zotero/rdf", lambda p, q, b: zotero.export_rdf())
