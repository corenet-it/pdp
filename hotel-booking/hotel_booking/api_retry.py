"""Retry transient client failures within a monotonic deadline."""
from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

T = TypeVar("T")


def with_backoff(
    operation: Callable[[], T],
    deadline_ms: int,
    *,
    retry_on: tuple[type[Exception], ...] = (TimeoutError, ConnectionError),
    wait: Callable[[int], int] = lambda ceiling: random.randint(0, ceiling),
    sleep: Callable[[int], None] = lambda ms: time.sleep(ms / 1000),
    now: Callable[[], float] = lambda: time.monotonic() * 1000,
) -> T:
    """Run an operation with full jitter and re-raise its final failure.

    The budget includes time spent in each attempt. The operation controls
    its own I/O timeout. For a booking, capture one key outside the operation
    and send it on every attempt.
    """
    if deadline_ms <= 0:
        raise ValueError("deadline_ms must be positive")

    deadline = now() + deadline_ms
    ceiling_ms = 100
    while True:
        try:
            return operation()
        except retry_on:
            pause_ms = wait(ceiling_ms)
            if now() + pause_ms >= deadline:
                raise
            sleep(pause_ms)
            if now() >= deadline:
                raise
            ceiling_ms = min(ceiling_ms * 2, 3200)
