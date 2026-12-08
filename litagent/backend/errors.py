class ApiError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details

    def payload(self):
        return {"ok": False, "error": {"code": self.code, "message": str(self), "details": self.details}}


class BadRequestError(ApiError):
    status, code = 400, "bad_request"


class NotFoundError(ApiError):
    status, code = 404, "not_found"


class MethodNotAllowedError(ApiError):
    status, code = 405, "method_not_allowed"


class ConflictError(ApiError):
    status, code = 409, "conflict"


class PayloadTooLargeError(ApiError):
    status, code = 413, "payload_too_large"


class InternalServerError(ApiError):
    pass
