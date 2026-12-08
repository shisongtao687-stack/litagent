def register(router, service):
    router.add("GET", "/api/health", lambda p, q, b: service.health())
    router.add("GET", "/api/status", lambda p, q, b: service.status())
