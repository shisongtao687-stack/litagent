from .. import schemas


def register(router, service):
    base = "/api/papers/{paper_id}"
    router.add("POST", "/api/search", lambda p, q, b: service.search(**schemas.search(b)))
    router.add("POST", base + "/snowball", lambda p, q, b: service.snowball(**p, **schemas.snowball(b)))
    router.add("POST", base + "/fetch", lambda p, q, b: service.fetch(**p, **schemas.fields(b)))
    router.add("POST", base + "/parse", lambda p, q, b: service.parse(**p, **schemas.parse(b)))
    router.add("POST", "/api/export", lambda p, q, b: service.export(**schemas.fields(b)))
    router.add("GET", "/api/synthesis", lambda p, q, b: service.synthesis())
    router.add("PUT", "/api/synthesis", lambda p, q, b: service.synthesis(schemas.synthesis(b)))
