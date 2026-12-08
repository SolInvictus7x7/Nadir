from .models import NadirErrorCode


class NadirError(Exception):
    """Domain error carrying a structured `NadirErrorCode`."""

    def __init__(self, code: NadirErrorCode, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"ERROR [{code.value}]: {message}")
