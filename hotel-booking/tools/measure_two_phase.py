"""Compare booking commit protocols against two disposable databases."""
from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from contextlib import closing
from datetime import date, timedelta
from statistics import median, quantiles
from time import perf_counter

import psycopg

from hotel_booking.notifications.internal import EmailNotificationSender
from hotel_booking.payments.internal import record_deposit
from hotel_booking.reservations import BookingResult, BookingService, DateRange, Guest, ReservationStore
from hotel_booking.reservations.internal import PostgresReservationStore
from hotel_booking.rooms import Room
from hotel_booking.two_phase import TwoPhaseBooking


class PlainCommits:
    """Comparison protocol. Use only on disposable databases."""

    def __init__(self, store: PostgresReservationStore, payments_url: str) -> None:
        self.store = store
        self.payments_url = payments_url

    def commit_booking(
        self,
        stay: DateRange,
        book: Callable[[ReservationStore], BookingResult],
        *,
        key: str | None = None,
        request_hash: str | None = None,
    ) -> BookingResult:
        with closing(psycopg.connect(self.store.dsn, autocommit=True)) as hotel:
            hotel.execute("BEGIN ISOLATION LEVEL READ COMMITTED")
            result = self.store.book_in_transaction(
                hotel, book, key=key, request_hash=request_hash,
            )
            if result.reservation_id is None or result.replayed:
                return result
            with closing(psycopg.connect(self.payments_url, autocommit=True)) as payment:
                payment.execute("BEGIN")
                record_deposit(
                    payment, result.reservation_id, (stay.check_out - stay.check_in).days,
                )
                hotel.execute("COMMIT")
                payment.execute("COMMIT")
            return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=date.fromisoformat, help="First unused date")
    parser.add_argument("--pairs", type=int, default=30, help="Number of measured pairs")
    args = parser.parse_args()
    if args.pairs < 2:
        parser.error("--pairs must be at least 2")
    hotel_url = os.getenv("P12B_TEST_HOTEL_URL")
    payments_url = os.getenv("P12B_TEST_PAYMENTS_URL")
    if not hotel_url or not payments_url:
        parser.error("Set P12B_TEST_HOTEL_URL and P12B_TEST_PAYMENTS_URL to disposable databases")

    store = PostgresReservationStore(hotel_url)
    room = Room("R7", "Standard")
    guest = Guest("P12b benchmark", "benchmark@example.com")
    notifications = EmailNotificationSender()
    services = {
        "plain": BookingService([room], store, notifications,
                                coordinator=PlainCommits(store, payments_url)),
        "two-phase": BookingService([room], store, notifications,
                                    coordinator=TwoPhaseBooking(store, payments_url)),
    }
    timings: dict[str, list[float]] = {mode: [] for mode in services}
    check_in = args.start
    warmup = 5
    for pair in range(warmup + args.pairs):
        order = tuple(services) if pair % 2 == 0 else tuple(reversed(services))
        for mode in order:
            check_out = check_in + timedelta(days=1)
            started = perf_counter()
            result = services[mode].reserve(guest, room, DateRange(check_in, check_out))
            elapsed_ms = (perf_counter() - started) * 1000
            if result.outcome != "Accepted":
                raise RuntimeError(f"{mode} booking for {check_in} returned {result.outcome}")
            if pair >= warmup:
                timings[mode].append(elapsed_ms)
            check_in = check_out

    print(f"{args.pairs} measured bookings per protocol after {warmup} warm-up pairs")
    for mode, samples in timings.items():
        p95 = quantiles(samples, n=20, method="inclusive")[18]
        print(f"{mode}: median {median(samples):.2f} ms, p95 {p95:.2f} ms")
    print(f"Median overhead: {median(timings['two-phase']) - median(timings['plain']):.2f} ms")


if __name__ == "__main__":
    main()
