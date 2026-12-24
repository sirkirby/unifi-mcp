"""Retry logic with exponential backoff."""

import asyncio
import logging
import math
from dataclasses import dataclass

from unifi_core.exceptions import UniFiError
from unifi_core.request_budget import RequestBudgetSpent

logger = logging.getLogger(__name__)


@dataclass
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 1.0
    max_delay: float = 30.0
    backoff_factor: float = 2.0
    retryable_exceptions: tuple = (UniFiError,)

    def __post_init__(self) -> None:
        self._validate()

    def _validate(self) -> None:
        # A negative max_retries made the retry loop run zero times and
        # raise the still-None last_error; a non-finite delay would sleep
        # forever. Reject both where the policy is built, with the field
        # named, instead of failing obscurely at call time.
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer")
        for name in ("base_delay", "max_delay", "backoff_factor"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite, non-negative number")
        if not isinstance(self.retryable_exceptions, tuple) or any(
            not (isinstance(exc, type) and issubclass(exc, BaseException)) for exc in self.retryable_exceptions
        ):
            raise ValueError("retryable_exceptions must be a tuple of exception classes")


async def retry_with_backoff(operation, policy: RetryPolicy | None = None):
    """Execute operation with exponential backoff retry."""
    if policy is None:
        policy = RetryPolicy()
    # The dataclass is mutable, so a policy edited after construction is
    # checked again before it can drive the loop.
    policy._validate()

    last_error = None
    for attempt in range(policy.max_retries + 1):
        try:
            return await operation()
        except RequestBudgetSpent:
            # A bounded read cannot pay for another attempt; retrying cannot help.
            raise
        except policy.retryable_exceptions as e:
            last_error = e
            if attempt < policy.max_retries:
                delay = min(policy.base_delay * (policy.backoff_factor**attempt), policy.max_delay)
                # Our own errors carry fixed guidance; any other exception's text can
                # quote controller responses or hosts, so only its class is logged.
                # Messages often end in a full stop already; strip it so the line
                # does not read "...valid.. Retrying".
                reason = str(e).rstrip(".") if isinstance(e, UniFiError) else type(e).__name__
                logger.warning(
                    "[retry] Attempt %d/%d failed: %s. Retrying in %.1fs",
                    attempt + 1,
                    policy.max_retries + 1,
                    reason,
                    delay,
                )
                await asyncio.sleep(delay)

    raise last_error
