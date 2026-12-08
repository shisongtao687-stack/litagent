from . import health, papers, workflow


def register_all_routes(router, service):
    for domain in (health, papers, workflow):
        domain.register(router, service)
