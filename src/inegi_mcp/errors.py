"""Structured error types for inegi-mcp."""


class InegiError(Exception):
    """Base error for all inegi-mcp failures."""


class InegiAuthMissingError(InegiError):
    """Raised when an optional token-gated endpoint is called explicitly without credentials."""


class InegiUpstreamError(InegiError):
    """Raised when an INEGI HTTP service fails or returns an invalid payload."""


class InegiSqlSafetyError(InegiError):
    """Raised when a SQL query violates read-only lakehouse guardrails."""


class InegiDownloadLimitError(InegiError):
    """Raised when an archive exceeds INEGI_MAX_DOWNLOAD_MB or fails integrity checks."""
