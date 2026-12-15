class ToolError(Exception):
    """Raised when a tool encounters an error."""

    def __init__(self, message):
        self.message = message


class EngineError(Exception):
    """Base exception for all engine errors"""


class TokenLimitExceeded(EngineError):
    """Exception raised when the token limit is exceeded"""
