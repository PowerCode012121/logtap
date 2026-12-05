"""Exception hierarchy for logtap."""

from __future__ import annotations


class LogtapError(Exception):
    """Base error for all logtap failures."""


class QuerySyntaxError(LogtapError):
    """Raised when a query pipeline string fails lexical or grammar parsing."""

    def __init__(
        self,
        message: str,
        *,
        query: str = "",
        pos: int = 0,
    ) -> None:
        self.message = message
        self.query = query
        self.pos = max(0, pos)
        super().__init__(self.format_error())

    def format_error(self) -> str:
        if not self.query:
            return self.message
        clamped = min(self.pos, len(self.query))
        pointer = " " * clamped + "^"
        return f"{self.message} (offset {self.pos})\n  {self.query}\n  {pointer}"


class EvaluationError(LogtapError):
    """Raised on invalid runtime evaluation or stage configuration."""


class InputFormatError(LogtapError):
    """Raised when an explicit input parser cannot decode input streams."""
