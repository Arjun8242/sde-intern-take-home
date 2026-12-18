from __future__ import annotations

from typing import Literal

ErrorCode = Literal[
    "forbidden",
    "not_found",
    "invalid_request",
    "needs_clarification",
]


class ToolError(Exception):
    def __init__(self, code: ErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


