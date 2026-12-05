from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import TypeVar

from fastapi import Response
from psycopg import OperationalError

from hotel_booking.reservations import ReservationStore

COOKIE_NAME = "hotel-wrote-at"
READ_FROM_HEADER = "Hotel-Read-From"
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MILLISECOND = timedelta(milliseconds=1)
_logger = logging.getLogger(__name__)
_Result = TypeVar("_Result")


class ReadYourWrites:
    def __init__(self, now: Callable[[], datetime], window_seconds: int) -> None:
        if window_seconds < 0:
            raise ValueError("The read-your-writes window must be nonnegative")
        self._now = now
        self._window_seconds = window_seconds

    def _now_ms(self) -> int:
        return (self._now() - _EPOCH) // _MILLISECOND

    def remember(self, response: Response) -> None:
        response.set_cookie(
            COOKIE_NAME, str(self._now_ms()), max_age=self._window_seconds,
            httponly=True, samesite="lax",
        )

    def prefers_primary(self, cookie: str | None) -> bool:
        if not cookie or len(cookie) > 15 or not cookie.isascii() or not cookie.isdecimal():
            return False
        elapsed_ms = self._now_ms() - int(cookie)
        return 0 <= elapsed_ms < self._window_seconds * 1000


def read_from_store(
    work: Callable[[ReservationStore], _Result],
    primary: ReservationStore,
    replica: ReservationStore | None,
) -> tuple[_Result, str]:
    if replica is not None:
        try:
            return work(replica), "replica"
        except OperationalError:
            _logger.warning("Replica read failed. Retrying on the primary.")
    return work(primary), "primary"
