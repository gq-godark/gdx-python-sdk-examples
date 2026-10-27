from __future__ import annotations


class GodarkError(Exception):
    """Base error for all SDK errors."""


class AuthenticationError(GodarkError):
    """API key auth failed."""


class SessionError(GodarkError):
    """ECDH session setup or rekey failed."""


class OrderError(GodarkError):
    """Order was rejected by the sequencer."""

    def __init__(
        self,
        message: str,
        error_code: str | None = None,
        user_message: str | None = None,
    ):
        super().__init__(message)
        self.error_code = error_code
        self.user_message = user_message


class RetryablePlace(OrderError):
    """Get Order confirmed this client id is absent. Retry the same client id.

    ``error_code`` stays ``ORDER_NOT_FOUND`` so existing callers still match.
    """


class ConnectionError(GodarkError):  # noqa: A001
    """WebSocket transport failure."""


class EncryptionError(GodarkError):
    """AES-GCM encryption or decryption failed."""


class AckDecryptError(EncryptionError):
    """An ack arrived but did not decrypt. The place may have been accepted."""


class RateLimitError(GodarkError):
    """The edge refused the call with HTTP 429. A place is not retried."""

    def __init__(self, message: str, *, retry_after_ms: int | None = None):
        super().__init__(message)
        self.retry_after_ms = retry_after_ms


class TimeoutError(GodarkError):  # noqa: A001
    """Command timed out waiting for response."""


class UnknownOutcome(GodarkError):
    """Place result is unknown because Get Order failed. Do not retry the place."""
