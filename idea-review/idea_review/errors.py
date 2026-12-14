"""The error type shared by the review store, file access, HTTP routes and the command line."""


class ReviewError(Exception):
    """A failure with a stable machine-readable code, a human message and an HTTP status."""

    def __init__(self, code, message, http_status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status

    def as_dict(self):
        return {"code": self.code, "message": self.message}
