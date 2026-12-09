from . import citations, health, papers, workflow, zotero


def register_all_routes(router, service):
    for domain in (citations, health, papers, workflow, zotero):
        domain.register(router, service)
