"""Error types and CLI exit codes."""


class CutlineError(Exception):
    """Base error with a stable machine-readable code."""

    exit_code = 2
    code = "error"

    def __init__(self, message, code=None, details=None, exit_code=None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details = details or {}
        if exit_code is not None:
            self.exit_code = exit_code

    def to_dict(self):
        out = {"code": self.code, "message": self.message}
        if self.details:
            out["details"] = self.details
        return out


class InputError(CutlineError):
    code = "input_error"


class StateError(CutlineError):
    code = "state_error"


class NotFoundError(CutlineError):
    code = "not_found"


class ConflictError(CutlineError):
    code = "conflict"


class MissingToolError(CutlineError):
    exit_code = 3
    code = "missing_tool"


class EngineError(CutlineError):
    code = "engine_error"
